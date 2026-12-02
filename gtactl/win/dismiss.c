// Runs inside the bottle during a launch and presses OK on GTA's "Minimum Recommended Hardware
// Check Failure" message box (a driver-version warning D3DMetal's NVIDIA identity triggers).
// Exits after the first dismissal or after the timeout given in seconds (default 300).
#include <windows.h>
#include <stdlib.h>
#include <wchar.h>

static BOOL CALLBACK find_box(HWND hwnd, LPARAM out) {
    wchar_t title[256];
    if (GetWindowTextW(hwnd, title, 256) && wcsncmp(title, L"Minimum Recommended Hardware", 28) == 0) {
        *(HWND *)out = hwnd;
        return FALSE;
    }
    return TRUE;
}

int main(int argc, char **argv) {
    int timeout = argc > 1 ? atoi(argv[1]) : 300;
    for (int waited = 0; waited < timeout * 2; waited++) {
        HWND box = NULL;
        EnumWindows(find_box, (LPARAM)&box);
        if (box) {
            PostMessageW(box, WM_COMMAND, MAKEWPARAM(IDOK, BN_CLICKED), 0);
            return 0;
        }
        Sleep(500);
    }
    return 1;
}
