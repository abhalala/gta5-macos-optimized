//! gtactl: provision, run, stop and tune GTA V Enhanced in Silo's Steam bottle, without Silo.
//!
//! The bottle must boot under the GAME environment: the Rockstar Games Library Service runs under
//! services.exe, which inherits whatever environment started the wineserver. Silo boots it with the
//! Steam client's environment and the service then fails its handshake/shared memory (error 159).

use std::env;
use std::fs;
use std::io::Write;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::thread::sleep;
use std::time::{Duration, Instant, SystemTime};

const APP_ID: &str = "3240220";

#[link(name = "CoreGraphics", kind = "framework")]
unsafe extern "C" {
    fn CGMainDisplayID() -> u32;
    fn CGDisplayPixelsWide(display: u32) -> usize;
    fn CGDisplayPixelsHigh(display: u32) -> usize;
}

/// The macOS desktop in points (e.g. 1710x1107 or 1920x1243 on the 15" Air's scaled modes). With
/// Wine's Retina mode off this is the largest size the game can output.
fn desktop_size() -> (usize, usize) {
    unsafe {
        let d = CGMainDisplayID();
        (CGDisplayPixelsWide(d), CGDisplayPixelsHigh(d))
    }
}

/// Largest 16:9 client area, capped at 1920x1080, that fits the desktop under the menu bar with a
/// macOS title bar on the window (1920x1080 at the 1920x1243 "More Space" mode).
fn windowed_size((w, h): (usize, usize)) -> (usize, usize) {
    let height = 1080.min(h.saturating_sub(70)).min(w * 9 / 16);
    (height * 16 / 9, height)
}

struct Paths {
    silo: PathBuf,
    wine: PathBuf,
    wineserver: PathBuf,
    prefix: PathBuf,
    game_dir: PathBuf,
    settings: PathBuf,
    docs: PathBuf,
    state: PathBuf,
}

impl Paths {
    fn new() -> Paths {
        let home = PathBuf::from(env::var("HOME").expect("HOME unset"));
        let silo = home.join("Library/Application Support/Silo");
        let runtime = silo.join("Runtimes/wine-cx-26.3.0");
        let prefix = silo.join("SteamBottle");
        let docs = prefix.join("drive_c/users/crossover/Documents/Rockstar Games/GTAV Enhanced");
        Paths {
            wine: runtime.join("bin/wine64"),
            wineserver: runtime.join("bin/wineserver"),
            game_dir: prefix
                .join("drive_c/Program Files (x86)/Steam/steamapps/common/Grand Theft Auto V Enhanced"),
            settings: docs.join("settings.xml"),
            docs,
            state: home.join("Library/Application Support/gtactl"),
            prefix,
            silo,
        }
    }

    fn runtime(&self) -> PathBuf {
        self.silo.join("Runtimes/wine-cx-26.3.0")
    }
}

/// GPTK / D3DMetal launch environment (matches Silo's GPTK launch of this game).
fn game_env(p: &Paths, cmd: &mut Command) {
    let r = p.runtime();
    let dxvk = p.silo.join("Runtimes/dxvk-v1.10.3-cx26.3.0");
    let ext = r.join("lib/external");
    cmd.env("WINEPREFIX", &p.prefix)
        .env("DYLD_FALLBACK_FRAMEWORK_PATH", &ext)
        .env(
            "DYLD_FALLBACK_LIBRARY_PATH",
            format!(
                "{}:{}:{}:/usr/lib",
                ext.display(),
                dxvk.join("lib").display(),
                r.join("lib/silo-bundled").display()
            ),
        )
        .env(
            "WINEDLLOVERRIDES",
            "d3d9,d3d10,*d3d10_1,*d3d10core,*d3d11,*d3d12,*d3d12core,*dxgi,*nvapi64,*nvngx=b",
        )
        .env("WINEMSYNC", "1")
        .env_remove("WINEESYNC")
        .env("ROSETTA_ADVERTISE_AVX", "1")
        .env("D3DM_ENABLE_METALFX", "1")
        // D3DM_ENABLE_METALFX alone makes D3DMetal report an NVIDIA adapter, which is what GTA needs
        // to offer DLSS and DLSS frame generation (-> MetalFX).
        // Tells CrossOver's win32u which backend is live, so it reports hardware GPU scheduling
        // (WDDM 2.7 caps). NVIDIA Streamline refuses DLSS frame generation without it.
        .env("CX_ACTIVE_GRAPHICS_BACKEND", "d3dmetal")
        .env("MTL_HUD_ENABLED", env::var("GTA_HUD").unwrap_or_else(|_| "1".into()))
        .env("WINEDEBUG", env::var("WINEDEBUG").unwrap_or_else(|_| "-all".into()))
        .env("SteamAppId", APP_ID)
        .env("SteamGameId", APP_ID)
        // Steam's CEF UI only paints on software GL.
        .env(
            "STEAM_CEF_COMMAND_LINE",
            "--no-sandbox --in-process-gpu --disable-gpu --disable-gpu-compositing \
             --use-gl=swiftshader --disable-software-rasterizer",
        )
        .env("STEAM_DISABLE_GPU_PROCESS", "1");
}

fn wine(p: &Paths, args: &[&str]) -> Command {
    let mut c = Command::new(&p.wine);
    game_env(p, &mut c);
    c.args(args);
    c
}

/// Run a wine command and return its stdout. Output goes through a temp FILE, not a pipe: wine
/// commands can start wineserver/services.exe, which inherit and hold a pipe open forever.
fn run_quiet(mut c: impl std::borrow::BorrowMut<Command>) -> Option<String> {
    let path = env::temp_dir().join(format!("gtactl-{}-{:?}.out", std::process::id(), Instant::now()));
    let file = fs::File::create(&path).ok()?;
    let status = c.borrow_mut().stdout(file).stderr(Stdio::null()).stdin(Stdio::null()).status();
    let out = fs::read_to_string(&path).unwrap_or_default();
    let _ = fs::remove_file(&path);
    status.ok()?;
    Some(out)
}

fn pgrep(pattern: &str) -> Vec<u32> {
    Command::new("pgrep")
        .args(["-f", pattern])
        .output()
        .map(|o| {
            String::from_utf8_lossy(&o.stdout)
                .lines()
                .filter_map(|l| l.trim().parse().ok())
                .collect()
        })
        .unwrap_or_default()
}

fn log(msg: &str) {
    let t = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    println!("[{t}] {msg}");
    let _ = std::io::stdout().flush();
}

// ---------------------------------------------------------------- bottle lifecycle

fn stop_bottle(p: &Paths) {
    let _ = run_quiet(Command::new(&p.wineserver).env("WINEPREFIX", &p.prefix).arg("-k"));
    let _ = run_quiet(Command::new(&p.wineserver).env("WINEPREFIX", &p.prefix).arg("-w"));
}

const WINESERVER_PATTERN: &str = "wine-cx-26.3.0/lib/wine/../../bin/wineserver";

fn booted_marker(p: &Paths) -> PathBuf {
    p.state.join("bottle.pid")
}

/// True when the running bottle is the one gtactl booted (game environment) and Steam is signed in,
/// so a launch can skip the ~75 s restart. A bottle booted by Silo or Steam itself never qualifies.
fn bottle_ready(p: &Paths) -> bool {
    let booted: Option<u32> = fs::read_to_string(booted_marker(p)).ok().and_then(|s| s.trim().parse().ok());
    booted.is_some() && booted == pgrep(WINESERVER_PATTERN).first().copied() && steam_active_pid(p) != 0
}

fn ensure_bottle(p: &Paths, retina: bool) -> Result<(), String> {
    if !retina && bottle_ready(p) {
        log("reusing the running bottle and Steam");
        return Ok(());
    }
    boot_and_start_steam(p, retina)
}

/// The game as wine shows it (`C:\...\GTA5_Enhanced.exe`), not any shell mentioning the name.
const GAME_PATTERN: &str = r"^C:\\.*GTA5_Enhanced(_BE)?\.exe";

fn game_running() -> bool {
    !pgrep(GAME_PATTERN).is_empty()
}

/// Live value of Steam's ActiveProcess pid, read through the running wineserver (user.reg on disk
/// is flushed lazily and can still hold a dead client's pid).
fn steam_active_pid(p: &Paths) -> u32 {
    let out = run_quiet(wine(p, &["reg", "query", r"HKCU\Software\Valve\Steam\ActiveProcess", "/v", "pid"]))
        .unwrap_or_default();
    out.split_whitespace()
        .find_map(|w| w.strip_prefix("0x").and_then(|h| u32::from_str_radix(h, 16).ok()))
        .unwrap_or(0)
}

fn boot_and_start_steam(p: &Paths, retina: bool) -> Result<(), String> {
    if game_running() {
        return Err("GTA is running; quit it (or `gtactl down`) before restarting the bottle".into());
    }
    log("stopping any running bottle");
    stop_bottle(p);
    log(&format!("booting bottle with the game environment (RetinaMode={})", if retina { "y" } else { "n" }));
    let retina_val = if retina { "y" } else { "n" };
    run_quiet(wine(p, &["reg", "add", r"HKCU\Software\Wine\Mac Driver", "/v", "RetinaMode", "/t", "REG_SZ", "/d", retina_val, "/f"]));
    run_quiet(wine(p, &["reg", "add", r"HKCU\Software\Valve\Steam\ActiveProcess", "/v", "pid", "/t", "REG_DWORD", "/d", "0", "/f"]));
    run_quiet(wine(p, &["wineboot", "-u"]));

    log("starting Steam");
    wine(
        p,
        &[
            "start", "/exec", "explorer", "/desktop=Steam,2880x1864",
            r"C:\Program Files (x86)\Steam\steam.exe",
            "-cef-disable-gpu", "-cef-disable-gpu-compositing", "-cef-in-process-gpu",
            "-cef-disable-sandbox", "-no-cef-sandbox", "-noverifyfiles", "-norepairfiles",
        ],
    )
    .stdin(Stdio::null())
    .stdout(Stdio::null())
    .stderr(Stdio::null())
    .spawn()
    .map_err(|e| format!("spawn steam: {e}"))?;

    let start = Instant::now();
    while steam_active_pid(p) == 0 {
        if start.elapsed() > Duration::from_secs(180) {
            return Err("Steam never registered its ActiveProcess pid".into());
        }
        sleep(Duration::from_secs(2));
    }
    // Steam re-executes itself (steam.exe -silent) after registering; let it finish signing in.
    let settle = env::var("GTA_STEAM_SETTLE").ok().and_then(|s| s.parse().ok()).unwrap_or(30);
    log(&format!("Steam registered; settling {settle}s for sign-in"));
    sleep(Duration::from_secs(settle));
    if let Some(pid) = pgrep(WINESERVER_PATTERN).first() {
        let _ = fs::write(booted_marker(p), pid.to_string());
    }
    Ok(())
}

/// Optional Win32 helper (built locally by the user from `win/dismiss.c` with mingw-w64) that
/// presses OK on the driver-version warning dialog. The repository ships source code only—no
/// precompiled `.exe`—so this is skipped gracefully if `dismiss.exe` has not been built locally.
fn spawn_dismisser(p: &Paths) {
    let candidates = [
        Some(p.state.join("dismiss.exe")),
        env::current_exe().ok().and_then(|e| e.parent().map(|d| d.join("dismiss.exe"))),
    ];
    let Some(path) = candidates.into_iter().flatten().find(|c| c.is_file()) else {
        return;
    };
    let mut c = Command::new(&p.wine);
    game_env(p, &mut c);
    let _ = c
        .arg(&path)
        .arg("600")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
}

fn launch_game(p: &Paths, extra: &[String]) -> Result<std::process::Child, String> {
    let exe = p.game_dir.join("PlayGTAV.exe");
    spawn_dismisser(p);
    let mut c = Command::new(&p.wine);
    game_env(p, &mut c);
    // -ignoreDifferentVideoCard: keep our settings when the reported adapter changes.
    c.current_dir(&p.game_dir)
        .arg(&exe)
        .arg("-nobattleye")
        .arg("-ignoreDifferentVideoCard")
        .args(extra);
    log(&format!("launching GTA V Enhanced (story mode, no BattlEye) {}", extra.join(" ")));
    c.spawn().map_err(|e| format!("spawn PlayGTAV: {e}"))
}

/// Force macOS Game Mode for the session. It never engages by itself for a Wine process (no app
/// bundle, no full-screen Space). It keeps other work off the cores the game uses; seen on the HUD
/// here: shown fps 43-54 with spikes before, 58-60 flat after, same session. `gamepolicyctl` ships
/// with Xcode; without it this is a no-op.
fn game_mode(on: bool) {
    let _ = Command::new("xcrun")
        .args(["gamepolicyctl", "game-mode", "set", if on { "on" } else { "auto" }])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
}

/// Bring the game window to the front once it exists. A launch from the background never gets
/// focus, and an unfocused game is composited by the window server instead of presented directly.
fn focus_game_when_up() {
    std::thread::spawn(|| {
        let start = Instant::now();
        while !game_running() && start.elapsed() < Duration::from_secs(300) {
            sleep(Duration::from_secs(2));
        }
        for _ in 0..2 {
            sleep(Duration::from_secs(18));
            let Some(pid) = pgrep(GAME_PATTERN).first().copied() else { return };
            let script = format!(
                "ObjC.import('AppKit'); \
                 $.NSRunningApplication.runningApplicationWithProcessIdentifier({pid}).activateWithOptions(3)"
            );
            let _ = Command::new("osascript")
                .args(["-l", "JavaScript", "-e", &script])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
    });
}

/// Wait while GTA5_Enhanced.exe is running (callers have already seen it start).
fn wait_game_exit(timeout: Duration) {
    let start = Instant::now();
    while game_running() && start.elapsed() < timeout {
        sleep(Duration::from_secs(3));
    }
}

// ---------------------------------------------------------------- settings presets

/// (key, value) pairs written into `<graphics>` / `<video>` of settings.xml.
fn preset(name: &str) -> Option<Vec<(&'static str, &'static str)>> {
    let common = vec![
        ("VSync", "1"), // 2 = Half caps at 30 fps
        ("FrameLimit", "0"),
        // Borderless, filling the screen at the desktop size (1920x1243: 1080p-wide, undistorted).
        // `Windowed=1` gives a normal macOS window instead. ScreenWidth/ScreenHeight are added by
        // apply_preset to fit the live desktop.
        ("Windowed", "2"),
        ("AnisotropicFiltering", "16"),
        ("Raytracing_Enabled", "false"),
        ("MotionBlurStrength", "0.000000"),
        // A background launch never gets focus; with pause-on-focus-loss the game stalls on loading.
        ("PauseOnFocusLoss", "0"),
    ];
    // DLSS on (D3DMetal -> MetalFX): Balanced renders 1114x721 -> 1920x1243 (seen on the Metal HUD).
    // Measured: native max ~25 fps; with DLSS the game is CPU-bound under Rosetta (GPU 16 ms,
    // frames 33 ms), so CPU-side cuts (population, extended distance) carry the frame rate.
    // DLSS frame generation is NOT offered on this setup: GTA resets FrameGenType=1 to 0 at startup.
    let dlss = [
        ("ResScalingType", "4"), // DLSS
        ("dlssQuality", "1"),    // Balanced (58%: 1114x721)
        ("FrameGenType", "0"),
        ("SamplingMode", "0"),
    ];
    let specific: Vec<(&str, &str)> = match name {
        // Recommended: High/Very High where it is cheap on the GPU, CPU-side load cut.
        "balanced" => dlss
            .into_iter()
            .chain([
                ("TextureQuality", "2"),
                ("ShaderQuality", "2"), // Very High: ~0-3% cost, enables parallax occlusion
                ("Tessellation", "3"),
                ("ShadowQuality", "2"),
                ("Shadow_SoftShadows", "3"),
                ("Shadow_LongShadows", "true"),
                ("UltraShadows_Enabled", "false"),
                ("ReflectionQuality", "2"),
                ("WaterQuality", "1"),
                ("ParticleQuality", "1"),
                ("GrassQuality", "2"),
                ("PostFX", "1"), // Very High/Ultra blur cutscenes under D3DMetal
                ("SSAOType", "1"), // HBAO
                ("LodScale", "0.800000"),
                ("MaxLodScale", "0.000000"),
                ("CityDensity", "0.500000"),
                ("PedVarietyMultiplier", "0.600000"),
                ("VehicleVarietyMultiplier", "0.600000"),
                ("Lighting_FogVolumes", "true"),
            ])
            .collect(),
        // Dense-city relief: same DLSS setup, lighter CPU and GPU load.
        "city" => dlss
            .into_iter()
            .chain([
                ("TextureQuality", "2"),
                ("ShaderQuality", "2"),
                ("Tessellation", "2"),
                ("ShadowQuality", "1"),
                ("Shadow_SoftShadows", "2"),
                ("Shadow_LongShadows", "false"),
                ("UltraShadows_Enabled", "false"),
                ("ReflectionQuality", "1"),
                ("WaterQuality", "1"),
                ("ParticleQuality", "0"),
                ("GrassQuality", "1"),
                ("PostFX", "1"),
                ("SSAOType", "1"),
                ("LodScale", "0.600000"),
                ("MaxLodScale", "0.000000"),
                ("CityDensity", "0.300000"),
                ("PedVarietyMultiplier", "0.400000"),
                ("VehicleVarietyMultiplier", "0.400000"),
                ("Lighting_FogVolumes", "false"),
            ])
            .collect(),
        // 60 fps first, looks second: everything at Normal/High, CPU load (population, distance) cut
        // hard, DLSS frame generation (-> MetalFX frame interpolation) on top.
        // Scaling is the combination picked by hand in the game menu as looking and playing best:
        // non-DLSS upscaler value 1 with the frame-scaling step above 3/4 (x0.833, about 1600x1036
        // -> 1920x1243). The real frame rate is CPU-bound (~22-25 fps with the GPU at 10-16 ms), so
        // the extra pixels over DLSS Balanced (1114x721) cost little, and only the interpolator is
        // temporal.
        "potato" => [
            ("ResScalingType", "1"),   // as saved by the menu; 4 = DLSS (MetalFX temporal)
            ("SamplingMode", "3"),     // frame scaling x0.833 (the menu step above 3/4)
            ("FrameGenType", "1"),     // DLSS frame generation
            ("dlssFrameGenMode", "0"), // 2x
            ("TextureQuality", "1"),
            ("ShaderQuality", "0"),
            ("Tessellation", "0"),
            ("ShadowQuality", "1"),
            ("Shadow_SoftShadows", "0"),
            ("Shadow_LongShadows", "false"),
            ("UltraShadows_Enabled", "false"),
            ("ReflectionQuality", "1"),
            ("WaterQuality", "0"),
            ("ParticleQuality", "0"),
            ("GrassQuality", "0"),
            ("PostFX", "0"),
            ("SSAOType", "0"),
            ("LodScale", "0.500000"),
            ("MaxLodScale", "0.000000"),
            ("CityDensity", "0.300000"),
            ("PedVarietyMultiplier", "0.300000"),
            ("VehicleVarietyMultiplier", "0.300000"),
            ("Lighting_FogVolumes", "false"),
        ]
        .into(),
        // Raster maximum (no raytracing): for benchmarking and shader warm-up.
        "max" => vec![
            ("ResScalingType", "0"), // native: no DLSS / frame generation
            ("FrameGenType", "0"),
            ("TextureQuality", "2"),
            ("ShaderQuality", "2"),
            ("ShadowQuality", "3"),
            ("Shadow_SoftShadows", "3"),
            ("ReflectionQuality", "3"),
            ("WaterQuality", "2"),
            ("ParticleQuality", "2"),
            ("GrassQuality", "3"),
            ("PostFX", "3"),
            ("LodScale", "1.000000"),
            ("MaxLodScale", "1.000000"),
            ("CityDensity", "1.000000"),
            ("PedVarietyMultiplier", "1.000000"),
            ("VehicleVarietyMultiplier", "1.000000"),
            ("Lighting_FogVolumes", "true"),
        ],
        _ => return None,
    };
    Some(common.into_iter().chain(specific).collect())
}

/// Replace `value="..."` on the `<Key ` element; returns false if the key is absent.
fn set_value(xml: &mut String, key: &str, value: &str) -> bool {
    let open = format!("<{key} value=\"");
    let Some(start) = xml.find(&open) else { return false };
    let vstart = start + open.len();
    let Some(len) = xml[vstart..].find('"') else { return false };
    xml.replace_range(vstart..vstart + len, value);
    true
}

/// Write a preset (+ overrides) into settings.xml; returns every (key, value) actually written.
fn apply_preset(p: &Paths, name: &str, extra: &[(String, String)]) -> Result<Vec<(String, String)>, String> {
    if game_running() {
        return Err("GTA is running; it rewrites settings.xml on exit. Quit it first.".into());
    }
    let pairs = preset(name).ok_or_else(|| format!("unknown preset {name} (potato|balanced|city|max)"))?;
    let mut xml = fs::read_to_string(&p.settings).map_err(|e| format!("read {}: {e}", p.settings.display()))?;
    let stamp = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    fs::write(p.settings.with_extension(format!("xml.bak.{stamp}")), &xml).map_err(|e| e.to_string())?;
    let mut written = Vec::new();
    let all: Vec<(String, String)> =
        pairs.into_iter().map(|(k, v)| (k.to_string(), v.to_string())).chain(extra.iter().cloned()).collect();
    let windowed = all.iter().rev().find(|(k, _)| k == "Windowed").is_some_and(|(_, v)| v == "1");
    let (w, h) = if windowed { windowed_size(desktop_size()) } else { desktop_size() };
    let size = [("ScreenWidth".to_string(), w.to_string()), ("ScreenHeight".to_string(), h.to_string())];
    let all = size.into_iter().chain(all);
    for (k, v) in all {
        if set_value(&mut xml, &k, &v) {
            written.retain(|(wk, _): &(String, String)| *wk != k);
            written.push((k, v));
        } else {
            eprintln!("warning: {k} not in settings.xml; skipped");
        }
    }
    // Stop GTA re-detecting a preset over ours.
    xml = xml.replace("<configSource>SMC_AUTO</configSource>", "<configSource>SMC_USER</configSource>");
    fs::write(&p.settings, xml).map_err(|e| e.to_string())?;
    println!("applied preset '{name}' to {}", p.settings.display());
    Ok(written)
}

fn get_value(xml: &str, key: &str) -> Option<String> {
    let open = format!("<{key} value=\"");
    let start = xml.find(&open)? + open.len();
    let len = xml[start..].find('"')?;
    Some(xml[start..start + len].to_string())
}

/// Keys whose live value differs from what we wrote (GTA resets settings it rejects).
fn settings_mismatches(p: &Paths, written: &[(String, String)]) -> Vec<String> {
    let xml = fs::read_to_string(&p.settings).unwrap_or_default();
    written
        .iter()
        .filter_map(|(k, v)| match get_value(&xml, k) {
            Some(live) if live == *v => None,
            live => Some(format!("{k}: wrote {v}, live {}", live.unwrap_or_else(|| "missing".into()))),
        })
        .collect()
}

// ---------------------------------------------------------------- background supervisor

fn pid_file(p: &Paths) -> PathBuf {
    p.state.join("supervisor.pid")
}

fn supervisor_pid(p: &Paths) -> Option<u32> {
    let pid: u32 = fs::read_to_string(pid_file(p)).ok()?.trim().parse().ok()?;
    Command::new("kill")
        .args(["-0", &pid.to_string()])
        .stderr(Stdio::null())
        .status()
        .ok()?
        .success()
        .then_some(pid)
}

/// Re-exec ourselves detached (own process group, output to a log file) and return at once.
fn spawn_supervisor(p: &Paths, args: &[String]) -> Result<(), String> {
    if let Some(pid) = supervisor_pid(p) {
        return Err(format!("already running (supervisor pid {pid}); `gtactl down` first"));
    }
    fs::create_dir_all(&p.state).map_err(|e| e.to_string())?;
    let log_path = p.state.join("gtactl.log");
    let out = fs::File::create(&log_path).map_err(|e| e.to_string())?;
    let err = out.try_clone().map_err(|e| e.to_string())?;
    let child = Command::new(env::current_exe().map_err(|e| e.to_string())?)
        .arg("__supervise")
        .args(args)
        .stdin(Stdio::null())
        .stdout(out)
        .stderr(err)
        .process_group(0)
        .spawn()
        .map_err(|e| format!("spawn supervisor: {e}"))?;
    fs::write(pid_file(p), child.id().to_string()).map_err(|e| e.to_string())?;
    println!("started in background (pid {}), log: {}", child.id(), log_path.display());
    Ok(())
}

struct RunOpts {
    retina: bool,
    game_only: bool,
    down_after: bool,
    game_args: Vec<String>,
}

fn parse_run_opts(args: &[String]) -> RunOpts {
    let mut o = RunOpts { retina: false, game_only: false, down_after: false, game_args: vec![] };
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--retina" => o.retina = true,
            "--game-only" => o.game_only = true,
            "--down-after" => o.down_after = true,
            "--" => o.game_args.extend(it.by_ref().cloned()),
            other => o.game_args.push(other.to_string()),
        }
    }
    o
}

fn supervise(p: &Paths, args: &[String]) -> Result<(), String> {
    let o = parse_run_opts(args);
    if !o.game_only {
        ensure_bottle(p, o.retina)?;
    }
    let mut launcher = launch_game(p, &o.game_args)?;
    game_mode(true);
    focus_game_when_up();
    let code = launcher.wait().map(|s| s.code().unwrap_or(-1)).unwrap_or(-1);
    log(&format!("PlayGTAV exited with {code}; waiting for the game to close"));
    wait_game_exit(Duration::from_secs(60 * 60 * 12));
    game_mode(false);
    log("game closed");
    if o.down_after {
        stop_bottle(p);
        log("bottle stopped");
    }
    let _ = fs::remove_file(pid_file(p));
    Ok(())
}

fn down(p: &Paths) {
    if let Some(pid) = supervisor_pid(p) {
        let _ = Command::new("kill").arg(pid.to_string()).status();
    }
    let _ = run_quiet(wine(p, &["taskkill", "/f", "/im", "GTA5_Enhanced.exe"]));
    let _ = run_quiet(wine(p, &["taskkill", "/f", "/im", "steam.exe"]));
    sleep(Duration::from_secs(2));
    stop_bottle(p);
    game_mode(false);
    let _ = fs::remove_file(pid_file(p));
    println!("stopped GTA, Steam and the bottle");
}

fn status(p: &Paths) {
    let up = |pat: &str| if pgrep(pat).is_empty() { "no" } else { "yes" };
    println!("bottle (wineserver): {}", up("wine-cx-26.3.0/lib/wine/../../bin/wineserver"));
    println!("steam.exe:           {}", up("Steam\\\\steam.exe"));
    println!("GTA5_Enhanced.exe:   {}", if game_running() { "yes" } else { "no" });
    match supervisor_pid(p) {
        Some(pid) => println!("supervisor:          pid {pid}"),
        None => println!("supervisor:          not running"),
    }
}

// ---------------------------------------------------------------- benchmark

fn newest_benchmark(dir: &Path, since: SystemTime) -> Option<PathBuf> {
    let mut best: Option<(SystemTime, PathBuf)> = None;
    let mut stack = vec![dir.to_path_buf()];
    while let Some(d) = stack.pop() {
        for e in fs::read_dir(&d).ok()?.flatten() {
            let path = e.path();
            let Ok(meta) = e.metadata() else { continue };
            if meta.is_dir() {
                stack.push(path);
            } else if path.file_name().is_some_and(|n| n.to_string_lossy().starts_with("Benchmark-")) {
                let m = meta.modified().ok()?;
                if m > since && best.as_ref().is_none_or(|(t, _)| m > *t) {
                    best = Some((m, path));
                }
            }
        }
    }
    best.map(|(_, p)| p)
}

/// Benchmark a preset without changing what the user plays with: settings.xml is put back after.
fn bench(
    p: &Paths,
    preset_name: &str,
    iterations: u32,
    extra: &[(String, String)],
    game_args: &[String],
) -> Result<(), String> {
    let original = fs::read_to_string(&p.settings).ok();
    let result = run_bench(p, preset_name, iterations, extra, game_args);
    game_mode(false);
    if let Some(xml) = original {
        wait_game_exit(Duration::from_secs(30)); // the game rewrites settings.xml on exit
        let _ = fs::write(&p.settings, xml);
    }
    result
}

fn run_bench(
    p: &Paths,
    preset_name: &str,
    iterations: u32,
    extra: &[(String, String)],
    game_args: &[String],
) -> Result<(), String> {
    // Uncapped by default: with VSync on, a frame that misses 16.7 ms is held to 33 or 50 ms, which
    // hides how far a configuration is from 60. Overrides in `extra` still win.
    let uncapped = [("VSync", "0"), ("FrameLimit", "0")].map(|(k, v)| (k.to_string(), v.to_string()));
    let extra: Vec<(String, String)> = uncapped.into_iter().chain(extra.iter().cloned()).collect();
    let written = apply_preset(p, preset_name, &extra)?;
    let written_for_results = written.clone();
    let since = SystemTime::now();
    ensure_bottle(p, false)?;
    let mut args = vec![
        "-benchmark".to_string(),
        "-benchmarkIterations".to_string(),
        iterations.to_string(),
        "-benchmarkFrameTimes".to_string(),
        "-benchmarknoaudio".to_string(),
    ];
    args.extend(game_args.iter().cloned());
    // GTA rewrites settings.xml at startup when it rejects them (e.g. adapter change -> auto preset).
    // Check 60 s after the game appears; on mismatch kill the run so it can't be measured.
    let checker = std::thread::spawn(move || {
        let p = Paths::new();
        let start = Instant::now();
        while !game_running() && start.elapsed() < Duration::from_secs(300) {
            sleep(Duration::from_secs(2));
        }
        sleep(Duration::from_secs(60));
        let bad = settings_mismatches(&p, &written);
        if !bad.is_empty() {
            let _ = run_quiet(wine(&p, &["taskkill", "/f", "/im", "GTA5_Enhanced.exe"]));
        }
        bad
    });
    let mut launcher = launch_game(p, &args)?;
    game_mode(true);
    focus_game_when_up();
    let start = Instant::now();
    while !game_running() && start.elapsed() < Duration::from_secs(300) {
        sleep(Duration::from_secs(2));
    }
    if !game_running() {
        let _ = launcher.kill();
        return Err("NO_GAME: GTA5_Enhanced.exe never started (see launcher.log)".into());
    }
    // The game writes its results, then often hangs on "Quitting Grand Theft Auto V". Stop it once a
    // new Benchmark-*.txt has been stable for 15 s.
    let deadline = Instant::now() + Duration::from_secs(60 * 45);
    while game_running() && Instant::now() < deadline {
        if let Some(f) = newest_benchmark(&p.docs, since) {
            let settled = fs::metadata(&f)
                .and_then(|m| m.modified())
                .map(|m| m.elapsed().unwrap_or_default() > Duration::from_secs(15))
                .unwrap_or(false);
            if settled {
                log("benchmark results written; stopping the game");
                let _ = run_quiet(wine(p, &["taskkill", "/f", "/im", "GTA5_Enhanced.exe"]));
                break;
            }
        }
        sleep(Duration::from_secs(5));
    }
    wait_game_exit(Duration::from_secs(60));
    let _ = launcher.kill();
    let _ = launcher.wait();
    let mut bad = checker.join().unwrap_or_default();
    let Some(f) = newest_benchmark(&p.docs, since) else {
        return Err(format!("NO_RESULT: no Benchmark-*.txt written under {}", p.docs.display()));
    };
    let text = fs::read_to_string(&f).unwrap_or_default();
    // The results file records the settings the game actually ran with ("Key: value").
    for (k, v) in &written_for_results {
        let used = text.lines().find_map(|l| l.strip_prefix(&format!("{k}: ")).map(str::trim));
        if let Some(used) = used {
            if used != v {
                bad.push(format!("{k}: wrote {v}, benchmark ran with {used}"));
            }
        }
    }
    println!("benchmark result: {}", f.display());
    print!("{text}");
    if !bad.is_empty() {
        return Err(format!("SETTINGS_MISMATCH (run discarded): {}", bad.join("; ")));
    }
    Ok(())
}

// ---------------------------------------------------------------- cli

const USAGE: &str = "gtactl: run GTA V Enhanced from Silo's Steam bottle without Silo

usage:
  gtactl up [--retina] [--down-after] [-- GAME_ARGS...]   provision bottle + Steam, start GTA (background)
  gtactl game [-- GAME_ARGS...]                            start GTA into the running bottle (background)
  gtactl down                                              stop GTA, Steam and the bottle
  gtactl status
  gtactl preset <potato|balanced|city|max> [Key=Value ...]         write settings.xml (GTA must be closed)
  gtactl bench <potato|balanced|city|max> [iterations] [Key=Value ...] [-- GAME_ARGS...]
                                                           benchmark a preset uncapped (VSync off), then
                                                           restore settings.xml

env: GTA_HUD=0 (hide the Metal HUD, default shown)  GTA_STEAM_SETTLE=seconds (default 30)";

fn main() -> ExitCode {
    let p = Paths::new();
    let args: Vec<String> = env::args().skip(1).collect();
    let rest = args.get(1..).unwrap_or(&[]).to_vec();
    let result = match args.first().map(String::as_str) {
        Some("up" | "game") if game_running() => Err("GTA is already running; `gtactl down` first".into()),
        Some("up") => spawn_supervisor(&p, &rest),
        Some("game") => {
            let mut a = vec!["--game-only".to_string()];
            a.extend(rest);
            spawn_supervisor(&p, &a)
        }
        Some("down") => {
            down(&p);
            Ok(())
        }
        Some("status") => {
            status(&p);
            Ok(())
        }
        Some("preset") => match rest.first() {
            Some(name) => {
                let extra = rest[1..]
                    .iter()
                    .filter_map(|kv| kv.split_once('=').map(|(k, v)| (k.to_string(), v.to_string())))
                    .collect::<Vec<_>>();
                apply_preset(&p, name, &extra).map(|_| ())
            }
            None => Err(USAGE.into()),
        },
        Some("bench") => match rest.first() {
            Some(name) => {
                let split = rest.iter().position(|a| a == "--").unwrap_or(rest.len());
                let (ours, game) = (&rest[1..split], rest.get(split + 1..).unwrap_or(&[]));
                let n = ours.first().and_then(|s| s.parse().ok()).unwrap_or(1);
                let extra = ours
                    .iter()
                    .filter_map(|kv| kv.split_once('=').map(|(k, v)| (k.to_string(), v.to_string())))
                    .collect::<Vec<_>>();
                bench(&p, name, n, &extra, game)
            }
            None => Err(USAGE.into()),
        },
        Some("__supervise") => {
            let r = supervise(&p, &rest);
            let _ = fs::remove_file(pid_file(&p));
            r
        }
        _ => Err(USAGE.into()),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}
