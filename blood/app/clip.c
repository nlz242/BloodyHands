// The clipboard's HTML, which `ui` has no way to read. Everything else about the clipboard is done in Blood.
#include <stdint.h>

// Copies it to `out` and returns its size. When that is more than `cap`, nothing was copied. 0 means there is none.
uint64_t bloodyhands_clipboard_html(uint8_t *out, uint64_t cap);

#ifdef _WIN32
#include <windows.h>
#include <shellapi.h>
#include <string.h>

uint64_t bloodyhands_clipboard_html(uint8_t *out, uint64_t cap) {
    const UINT format = RegisterClipboardFormatW(L"HTML Format");
    // Copied files keep their own way into a message.
    if (!format || IsClipboardFormatAvailable(CF_HDROP) || !IsClipboardFormatAvailable(format)) return 0;
    if (!OpenClipboard(NULL)) return 0;
    uint64_t size = 0;
    const HANDLE held = GetClipboardData(format);
    const void *data = held ? GlobalLock(held) : NULL;
    if (data) {
        size = (uint64_t)strnlen((const char *)data, GlobalSize(held));
        if (size <= cap) memcpy(out, data, (size_t)size);
        GlobalUnlock(held);
    }
    CloseClipboard();
    return size;
}
#else
// There a program of the system is asked, see pasted.blood.
uint64_t bloodyhands_clipboard_html(uint8_t *out, uint64_t cap) {
    (void)out;
    (void)cap;
    return 0;
}
#endif
