// Menu bar front end for gtactl: Start / Start game only / Stop / status dot.
// Build: see build.sh. Runs as an LSUIElement agent (no Dock icon).
// Also driven by URL: `open gtamenu://up`, `gtamenu://game`, `gtamenu://down`.
import AppKit
import AVFoundation

final class AppDelegate: NSObject, NSApplicationDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let gtactl = (NSHomeDirectory() as NSString).appendingPathComponent(".local/bin/gtactl")
    private var timer: Timer?
    private var gameUp = false
    private var bottleUp = false
    private var busy = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in self?.refresh() }
    }

    private func run(_ args: [String], completion: ((String, Int32) -> Void)? = nil) {
        DispatchQueue.global(qos: .utility).async {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: self.gtactl)
            p.arguments = args
            let pipe = Pipe()
            p.standardOutput = pipe
            p.standardError = pipe
            var out = ""
            var code: Int32 = -1
            do {
                try p.run()
                out = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
                p.waitUntilExit()
                code = p.terminationStatus
            } catch {
                out = "gtactl not found at \(self.gtactl)"
            }
            DispatchQueue.main.async { completion?(out, code) }
        }
    }

    private func refresh() {
        run(["status"]) { out, _ in
            self.gameUp = out.contains("GTA5_Enhanced.exe:   yes")
            self.bottleUp = out.contains("bottle (wineserver): yes")
            self.rebuildMenu()
        }
    }

    private func rebuildMenu() {
        let symbol = gameUp ? "car.fill" : (bottleUp ? "car" : "car")
        let image = NSImage(systemSymbolName: symbol, accessibilityDescription: "GTA")
        image?.isTemplate = !gameUp
        item.button?.image = image
        item.button?.contentTintColor = gameUp ? .systemGreen : nil

        let menu = NSMenu()
        let state = busy ? "Working…" : gameUp ? "GTA running" : bottleUp ? "Bottle running, GTA closed" : "Stopped"
        menu.addItem(withTitle: state, action: nil, keyEquivalent: "")
        menu.addItem(.separator())
        addAction(menu, "Start GTA", #selector(startAll), enabled: !gameUp && !busy)
        addAction(menu, "Start GTA (Steam already up)", #selector(startGame), enabled: bottleUp && !gameUp && !busy)
        addAction(menu, "Stop everything", #selector(stopAll), enabled: (bottleUp || gameUp) && !busy)
        menu.addItem(.separator())
        let presets = NSMenuItem(title: "Graphics preset", action: nil, keyEquivalent: "")
        let sub = NSMenu()
        sub.autoenablesItems = false
        for name in ["potato", "balanced", "city", "max"] {
            let mi = NSMenuItem(title: name, action: #selector(applyPreset(_:)), keyEquivalent: "")
            mi.target = self
            mi.representedObject = name
            mi.isEnabled = !gameUp && !busy
            sub.addItem(mi)
        }
        presets.submenu = sub
        menu.addItem(presets)
        addAction(menu, "Open log", #selector(openLog), enabled: true)
        menu.addItem(.separator())
        menu.addItem(withTitle: "Restart menu", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "")
        item.menu = menu
    }

    private func addAction(_ menu: NSMenu, _ title: String, _ sel: Selector, enabled: Bool) {
        let mi = NSMenuItem(title: title, action: enabled ? sel : nil, keyEquivalent: "")
        mi.target = self
        menu.addItem(mi)
    }

    private func perform(_ args: [String]) {
        busy = true
        rebuildMenu()
        run(args) { out, code in
            self.busy = false
            let trimmed = out.trimmingCharacters(in: .whitespacesAndNewlines)
            if code != 0 { self.notify(trimmed.isEmpty ? "gtactl \(args.joined(separator: " ")) failed" : trimmed) }
            self.refresh()
        }
    }

    private func notify(_ text: String) {
        let alert = NSAlert()
        alert.messageText = "gtactl"
        alert.informativeText = text
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
    }

    /// The game opens the microphone while it starts (voice chat). macOS attributes that to this
    /// app, the one that launched it. Until the permission has an answer the game's startup thread
    /// is killed for a privacy violation and the game hangs on its legal screen (Social Club UI
    /// stuck in WAIT_BROWSER). Either answer works; the game is only started once there is one.
    private func launch(_ args: [String]) {
        guard AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined else { return perform(args) }
        NSApp.activate(ignoringOtherApps: true)
        AVCaptureDevice.requestAccess(for: .audio) { _ in DispatchQueue.main.async { self.perform(args) } }
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        for url in urls {
            switch url.host {
            case "up": startAll()
            case "game": startGame()
            case "down": stopAll()
            default: notify("unknown action \(url.absoluteString)")
            }
        }
    }

    @objc private func startAll() { launch(["up"]) }
    @objc private func startGame() { launch(["game"]) }
    @objc private func stopAll() { perform(["down"]) }
    @objc private func applyPreset(_ sender: NSMenuItem) {
        if let name = sender.representedObject as? String { perform(["preset", name]) }
    }
    @objc private func openLog() {
        let log = (NSHomeDirectory() as NSString)
            .appendingPathComponent("Library/Application Support/gtactl/gtactl.log")
        NSWorkspace.shared.open(URL(fileURLWithPath: log))
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
