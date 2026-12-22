/* winusb_proxy.c - drop-in winusb.dll that serves a virtual Skylanders portal
 * (VID 1430 PID 1F17) from shared memory and forwards everything else to the
 * real System32 DLL.
 *
 * READ THIS: a host only uses this file if it loads "winusb.dll" by plain name.
 * Current Xenia Canary does not. Its statically linked libusb loads
 * <System32>\winusb.dll by absolute path, so use the USB/IP bridge there
 * (see README.md). Both clients use the same shared memory.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include "shared_portal.h"

/* winusb.h is not included on purpose: its declarations would clash. */
typedef void *WUH;
#pragma pack(push, 1)
typedef struct { UCHAR bLength, bDescriptorType, bInterfaceNumber, bAlternateSetting,
    bNumEndpoints, bInterfaceClass, bInterfaceSubClass, bInterfaceProtocol, iInterface; } IfaceDesc;
#pragma pack(pop)
typedef struct { int PipeType; UCHAR PipeId; USHORT MaximumPacketSize; UCHAR Interval; } PipeInfo;

static const UCHAR kDevice[18] = {18, 1, 0x00, 0x02, 0xFF, 0, 0, 64, 0x30, 0x14, 0x17, 0x1F,
                                  0x50, 0x53, 0, 0, 0, 1};
static const UCHAR kConfig[32] = {9, 2, 32, 0, 1, 1, 0, 0x80, 250, 9, 4, 0, 0, 2, 0xFF, 0, 0, 0,
                                  7, 5, 0x81, 3, 32, 0, 1, 7, 5, 0x02, 3, 32, 0, 1};

static HMODULE g_real;
static SharedPortal *g_sp;
static int g_portal;                               /* its address is our handle */
#define IS_PORTAL(h) ((h) == (WUH)&g_portal)

static FARPROC Real(const char *name) {
    if (!g_real) {                                 /* never from DllMain (loader lock) */
        char path[MAX_PATH + 16];
        UINT n = GetSystemDirectoryA(path, MAX_PATH);
        if (!n || n >= MAX_PATH) return NULL;
        lstrcpyA(path + n, "\\winusb.dll");
        g_real = LoadLibraryA(path);
    }
    return g_real ? GetProcAddress(g_real, name) : NULL;
}

static SharedPortal *Shared(void) {
    if (!g_sp) {                                   /* either side may create it first */
        HANDLE m = CreateFileMappingA(INVALID_HANDLE_VALUE, NULL, PAGE_READWRITE, 0,
                                      SP_TOTAL_SIZE, SP_MAPPING_NAME);
        if (m) g_sp = (SharedPortal *)MapViewOfFile(m, FILE_MAP_ALL_ACCESS, 0, 0, SP_TOTAL_SIZE);
    }
    return g_sp;
}

static BOOL Fail(DWORD error) { SetLastError(error); return FALSE; }

/* Finish synchronously, also for callers that passed an OVERLAPPED. */
static BOOL Done(ULONG n, PULONG transferred, LPOVERLAPPED ov) {
    if (transferred) *transferred = n;
    if (ov) { ov->Internal = 0; ov->InternalHigh = n; if (ov->hEvent) SetEvent(ov->hEvent); }
    return TRUE;
}

static BOOL CopyOut(const void *src, ULONG size, void *dst, ULONG cap, PULONG got) {
    ULONG n = size < cap ? size : cap;
    if (n && dst) memcpy(dst, src, n);
    if (got) *got = n;
    return TRUE;
}

/* FORWARD defines a call that goes to the real DLL, with the last argument as our answer. */
#define FORWARD(name, params, args, h, ...)                                       \
    BOOL WINAPI name params {                                                     \
        typedef BOOL (WINAPI *Fn) params;                                         \
        Fn fn;                                                                    \
        if (IS_PORTAL(h)) { __VA_ARGS__; }                                            \
        fn = (Fn)(void *)Real(#name);                                             \
        return fn ? fn args : Fail(ERROR_CALL_NOT_IMPLEMENTED);                   \
    }

BOOL WINAPI WinUsb_GetDescriptor(WUH, UCHAR, UCHAR, USHORT, PUCHAR, ULONG, PULONG);
BOOL WINAPI WinUsb_Free(WUH);

BOOL WINAPI WinUsb_Initialize(HANDLE dev, WUH *out) {
    typedef BOOL (WINAPI *Fn)(HANDLE, WUH *);
    BOOL spoof = dev == INVALID_HANDLE_VALUE || dev == NULL;
    if (!out) return Fail(ERROR_INVALID_PARAMETER);
    if (!spoof) {
        UCHAR d[18]; ULONG n = 0;
        Fn fn = (Fn)(void *)Real("WinUsb_Initialize");
        if (!fn) return Fail(ERROR_CALL_NOT_IMPLEMENTED);
        if (!fn(dev, out)) return FALSE;
        /* A physical portal belongs to the app: swap in the shared-memory one. */
        spoof = WinUsb_GetDescriptor(*out, 1, 0, 0, d, sizeof d, &n) && n == sizeof d &&
                d[8] == 0x30 && d[9] == 0x14 && d[10] == 0x17 && d[11] == 0x1F &&
                sp_ready(Shared());
        if (!spoof) return TRUE;
        WinUsb_Free(*out);
    }
    if (!sp_ready(Shared())) return Fail(ERROR_DEVICE_NOT_CONNECTED);
    sp_store(&g_sp->client_pid, GetCurrentProcessId());
    *out = (WUH)&g_portal;
    return TRUE;
}

FORWARD(WinUsb_Free, (WUH h), (h), h, sp_store(&g_sp->client_pid, 0); return TRUE)

FORWARD(WinUsb_ReadPipe, (WUH h, UCHAR pipe, PUCHAR buf, ULONG len, PULONG got, LPOVERLAPPED ov),
        (h, pipe, buf, len, got, ov), h, {
    uint8_t frame[SP_FRAME_SIZE];
    if (!sp_ready(g_sp)) return Fail(ERROR_DEVICE_NOT_CONNECTED);
    if (pipe != 0x81 || !buf) return Fail(ERROR_INVALID_PARAMETER);
    sp_read_frame(g_sp, frame);
    if (len > SP_FRAME_SIZE) len = SP_FRAME_SIZE;
    memcpy(buf, frame, len);
    return Done(len, got, ov);
})

FORWARD(WinUsb_WritePipe, (WUH h, UCHAR pipe, PUCHAR buf, ULONG len, PULONG put, LPOVERLAPPED ov),
        (h, pipe, buf, len, put, ov), h, {
    if (!sp_ready(g_sp)) return Fail(ERROR_DEVICE_NOT_CONNECTED);
    if (pipe != 0x02 || !buf) return Fail(ERROR_INVALID_PARAMETER);
    sp_push_out(g_sp, buf, len);
    return Done(len, put, ov);
})

FORWARD(WinUsb_GetDescriptor, (WUH h, UCHAR type, UCHAR idx, USHORT lang, PUCHAR buf, ULONG len, PULONG got),
        (h, type, idx, lang, buf, len, got), h, {
    if (type == 1) return CopyOut(kDevice, sizeof kDevice, buf, len, got);
    if (type == 2) return CopyOut(kConfig, sizeof kConfig, buf, len, got);
    return Fail(ERROR_NOT_SUPPORTED);
})

FORWARD(WinUsb_QueryInterfaceSettings, (WUH h, UCHAR alt, IfaceDesc *out), (h, alt, out), h, {
    if (alt) return Fail(ERROR_NO_MORE_ITEMS);
    memcpy(out, kConfig + 9, 9);
    return TRUE;
})

FORWARD(WinUsb_QueryPipe, (WUH h, UCHAR alt, UCHAR idx, PipeInfo *out), (h, alt, idx, out), h, {
    if (alt || idx > 1) return Fail(ERROR_NO_MORE_ITEMS);
    out->PipeType = 3;                             /* UsbdPipeTypeInterrupt */
    out->PipeId = idx ? 0x02 : 0x81;
    out->MaximumPacketSize = SP_FRAME_SIZE;
    out->Interval = 1;
    return TRUE;
})

FORWARD(WinUsb_GetOverlappedResult, (WUH h, LPOVERLAPPED ov, LPDWORD n, BOOL wait), (h, ov, n, wait), h, {
    *n = (DWORD)ov->InternalHigh;                  /* already finished in Done() */
    return TRUE;
})

FORWARD(WinUsb_QueryDeviceInformation, (WUH h, ULONG type, PULONG len, PVOID buf), (h, type, len, buf), h, {
    if (type != 1 || !len || !*len || !buf) return Fail(ERROR_INVALID_PARAMETER);
    *(PUCHAR)buf = 1; *len = 1;                    /* low/full speed */
    return TRUE;
})

FORWARD(WinUsb_GetCurrentAlternateSetting, (WUH h, PUCHAR alt), (h, alt), h, *alt = 0; return TRUE)
FORWARD(WinUsb_SetCurrentAlternateSetting, (WUH h, UCHAR alt), (h, alt), h, return alt ? Fail(ERROR_NOT_FOUND) : TRUE)
FORWARD(WinUsb_GetAssociatedInterface, (WUH h, UCHAR i, WUH *out), (h, i, out), h, return Fail(ERROR_NO_MORE_ITEMS))
FORWARD(WinUsb_SetPipePolicy, (WUH h, UCHAR p, ULONG t, ULONG n, PVOID v), (h, p, t, n, v), h, return TRUE)
FORWARD(WinUsb_GetPipePolicy, (WUH h, UCHAR p, ULONG t, PULONG n, PVOID v), (h, p, t, n, v), h, return Fail(ERROR_NOT_SUPPORTED))
FORWARD(WinUsb_SetPowerPolicy, (WUH h, ULONG t, ULONG n, PVOID v), (h, t, n, v), h, return TRUE)
FORWARD(WinUsb_GetPowerPolicy, (WUH h, ULONG t, PULONG n, PVOID v), (h, t, n, v), h, return Fail(ERROR_NOT_SUPPORTED))
FORWARD(WinUsb_ResetPipe, (WUH h, UCHAR p), (h, p), h, return TRUE)
FORWARD(WinUsb_AbortPipe, (WUH h, UCHAR p), (h, p), h, return TRUE)
FORWARD(WinUsb_FlushPipe, (WUH h, UCHAR p), (h, p), h, return TRUE)
/* The 8-byte setup packet is passed by value, i.e. in one register on x64. */
FORWARD(WinUsb_ControlTransfer, (WUH h, ULONG64 setup, PUCHAR buf, ULONG len, PULONG got, LPOVERLAPPED ov),
        (h, setup, buf, len, got, ov), h, return Done(0, got, ov))

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID reserved) {
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) DisableThreadLibraryCalls(inst);
    return TRUE;
}
