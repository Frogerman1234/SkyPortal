/* shared_portal.h - shared-memory contract between the portal app (Python) and
 * whichever client Xenia is talking to (winusb.dll proxy or the USB/IP bridge).
 *
 * FROZEN LAYOUT. portal_app/shared_portal.py mirrors it byte for byte, and
 * tests/test_shared_memory.py compiles this file and cross-checks every offset.
 * Moving or resizing a field needs a new SP_VERSION on both sides. New fields may
 * be added inside padding, where an older client simply leaves them at zero.
 *
 * Rules
 *   - x86-64 little-endian only. Every counter is a naturally aligned uint32.
 *   - Ring counters run freely and wrap at 2^32; slot = counter & SP_RING_MASK.
 *     Each ring has exactly ONE producer and ONE consumer:
 *       out ring (Xenia -> app): client writes out_head, app writes out_tail
 *       in  ring (app -> Xenia): app writes in_head, client writes in_tail
 *   - Nothing in this file sleeps, locks or allocates.
 */
#ifndef SHARED_PORTAL_H
#define SHARED_PORTAL_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define SP_MAPPING_NAME   "Local\\SkyPortalShm_v1"
#define SP_MAGIC          0x50594B53u   /* 'S','K','Y','P' in memory */
#define SP_VERSION        1u
#define SP_FRAME_SIZE     32u           /* 0x20, always zero padded */
#define SP_RING_SLOTS     256u          /* power of two */
#define SP_RING_MASK      (SP_RING_SLOTS - 1u)
#define SP_OFF_OUT_RING   0x0400u
#define SP_OFF_IN_RING    0x2400u
#define SP_TOTAL_SIZE     0x4400u

typedef struct SharedPortal {
    /* 0x000 - written by the app */
    volatile uint32_t magic;            /* 0x000: SP_MAGIC, written last */
    volatile uint32_t version;          /* 0x004 */
    volatile uint32_t connected;        /* 0x008: 1 = present a portal to Xenia */
    volatile uint32_t mode;             /* 0x00C: 0 virtual, 1 pass-through (info) */
    volatile uint32_t heartbeat;        /* 0x010: app liveness counter */
    volatile uint32_t seq_offset;       /* 0x014: index of the S sequence byte */
    uint8_t  pad0[0x40 - 0x18];

    volatile uint32_t out_head;         /* 0x040: client */
    uint8_t  pad1[0x3C];
    volatile uint32_t out_tail;         /* 0x080: app */
    uint8_t  pad2[0x3C];
    volatile uint32_t in_head;          /* 0x0C0: app */
    uint8_t  pad3[0x3C];
    volatile uint32_t in_tail;          /* 0x100: client */
    uint8_t  pad4[0x3C];

    /* 0x140 - written by the app. Active buffer = status_index & 1. */
    volatile uint32_t status_index;     /* 0x140 */
    uint8_t  pad5[0x3C];

    /* 0x180 - written by the client */
    volatile uint32_t status_polls;     /* 0x180: S snapshots served; drives slot timing */
    volatile uint32_t out_dropped;      /* 0x184: frames lost because the app stalled */
    volatile uint32_t client_pid;       /* 0x188: 0 = no client attached */
    volatile uint32_t late_count;       /* 0x18C: USB answers slower than 50 ms (bridge) */
    volatile uint32_t worst_ms;         /* 0x190: slowest answer this session (bridge) */
    uint8_t  pad6[0x200 - 0x194];

    uint8_t  status[2][SP_FRAME_SIZE];  /* 0x200 */
    uint8_t  pad7[SP_OFF_OUT_RING - 0x240];

    uint8_t  out_ring[SP_RING_SLOTS][SP_FRAME_SIZE];   /* 0x0400 */
    uint8_t  in_ring[SP_RING_SLOTS][SP_FRAME_SIZE];    /* 0x2400 */
} SharedPortal;

#define SP_ASSERT(name, cond) typedef char sp_assert_##name[(cond) ? 1 : -1]
SP_ASSERT(out_head, offsetof(SharedPortal, out_head) == 0x040);
SP_ASSERT(out_tail, offsetof(SharedPortal, out_tail) == 0x080);
SP_ASSERT(in_head, offsetof(SharedPortal, in_head) == 0x0C0);
SP_ASSERT(in_tail, offsetof(SharedPortal, in_tail) == 0x100);
SP_ASSERT(index, offsetof(SharedPortal, status_index) == 0x140);
SP_ASSERT(polls, offsetof(SharedPortal, status_polls) == 0x180);
SP_ASSERT(status, offsetof(SharedPortal, status) == 0x200);
SP_ASSERT(out_ring, offsetof(SharedPortal, out_ring) == SP_OFF_OUT_RING);
SP_ASSERT(in_ring, offsetof(SharedPortal, in_ring) == SP_OFF_IN_RING);
SP_ASSERT(total, sizeof(SharedPortal) == SP_TOTAL_SIZE);

#if defined(_MSC_VER) && !defined(__clang__)
#include <intrin.h>
/* x86-64 loads/stores already have acquire/release order; stop the compiler. */
static __inline uint32_t sp_load(const volatile uint32_t *p) {
    uint32_t v = *p; _ReadWriteBarrier(); return v;
}
static __inline void sp_store(volatile uint32_t *p, uint32_t v) {
    _ReadWriteBarrier(); *p = v;
}
#define SP_INLINE static __inline
#else
#define sp_load(p)     __atomic_load_n((p), __ATOMIC_ACQUIRE)
#define sp_store(p, v) __atomic_store_n((p), (v), __ATOMIC_RELEASE)
#define SP_INLINE static inline
#endif

SP_INLINE int sp_ready(const SharedPortal *sp) {
    return sp && sp_load(&sp->magic) == SP_MAGIC && sp->version == SP_VERSION &&
           sp_load(&sp->connected) != 0;
}

/* Client: queue one command for the app. Returns 0 (and counts) when full. */
SP_INLINE int sp_push_out(SharedPortal *sp, const uint8_t *data, uint32_t len) {
    uint32_t head = sp->out_head;
    uint8_t *slot;
    if (head - sp_load(&sp->out_tail) >= SP_RING_SLOTS) {
        sp_store(&sp->out_dropped, sp->out_dropped + 1);
        return 0;
    }
    slot = sp->out_ring[head & SP_RING_MASK];
    if (len > SP_FRAME_SIZE) len = SP_FRAME_SIZE;
    memset(slot, 0, SP_FRAME_SIZE);
    memcpy(slot, data, len);
    sp_store(&sp->out_head, head + 1);
    return 1;
}

/* Client: next queued reply, else the current S snapshot. Bounded, never waits. */
SP_INLINE void sp_read_frame(SharedPortal *sp, uint8_t out[SP_FRAME_SIZE]) {
    uint32_t tail = sp->in_tail, index, polls;
    int tries;
    if (sp_load(&sp->in_head) != tail) {
        memcpy(out, sp->in_ring[tail & SP_RING_MASK], SP_FRAME_SIZE);
        sp_store(&sp->in_tail, tail + 1);
        return;
    }
    /* Double buffer: if the index moved during the copy, the app may already be
     * refilling the buffer we read, so take the newer one. At most four tries. */
    for (tries = 0; tries < 4; ++tries) {
        index = sp_load(&sp->status_index);
        memcpy(out, sp->status[index & 1], SP_FRAME_SIZE);
        if (sp_load(&sp->status_index) == index) break;
    }
    polls = sp->status_polls + 1;
    out[sp->seq_offset & (SP_FRAME_SIZE - 1)] = (uint8_t)polls;
    sp_store(&sp->status_polls, polls);
}

#endif /* SHARED_PORTAL_H */
