import Foundation

/// One native handle (a `dc_link *`) with a caller count, so it is freed
/// exactly once, after ``close()`` and when no call into the library is in
/// flight, and never on the thread that ended the call.
///
/// `dc_link_free` waits for a DNS lookup the library can't cancel, so on a
/// network whose DNS doesn't answer it can take the resolver's whole timeout.
/// The phone ends a call from the main actor, so the free runs on its own
/// background queue (``freeQueue``): the screen says "ended" at once, and a
/// new call's handle is its own, freed on its own turn.
///
/// The rules the bridge keeps: no call into the library after ``close()``
/// begins (``acquire()`` answers nil), and the free waits for the calls
/// already in flight (their ``release()``).
final class CallerCountedLink<Handle>: @unchecked Sendable {

    /// Every link's free, many at once: one stuck on DNS must not hold up
    /// another call's.
    static var freeQueue: DispatchQueue { sharedFreeQueue }

    private let lock = NSLock()
    private var handle: Handle?
    private var users = 0
    private var closed = false
    private let wake: @Sendable (Handle) -> Void
    private let free: @Sendable (Handle) -> Void
    private let queue: DispatchQueue

    /// `wake` is the library's close (it ends waits, never blocks); `free`
    /// the free that may block. Neither may capture the owner.
    init(queue: DispatchQueue = CallerCountedLink.freeQueue,
         wake: @escaping @Sendable (Handle) -> Void,
         free: @escaping @Sendable (Handle) -> Void) {
        self.queue = queue
        self.wake = wake
        self.free = free
    }

    /// Adopt a fresh handle; false when already closed or one is held (the
    /// caller then frees `made` itself, off the main thread).
    func install(_ made: Handle) -> Bool {
        lock.withLock {
            guard !closed, handle == nil else { return false }
            handle = made
            return true
        }
    }

    /// The handle for a call into the library, or nil once closed. Pair with
    /// ``release()``.
    func acquire() -> Handle? {
        lock.withLock {
            guard !closed, let handle else { return nil }
            users += 1
            return handle
        }
    }

    func release() {
        let toFree = lock.withLock { () -> Handle? in
            users -= 1
            return takeForFreeLocked()
        }
        if let toFree { freeLater(toFree) }
    }

    /// Idempotent. Wakes the library's waits, then frees (here when
    /// nobody is in it, else at the last ``release()``), always on the queue.
    func close() {
        let (toWake, toFree) = lock.withLock { () -> (Handle?, Handle?) in
            guard !closed else { return (nil, nil) }
            closed = true
            return (handle, takeForFreeLocked())
        }
        if let toWake { wake(toWake) }
        if let toFree { freeLater(toFree) }
    }

    /// Under the lock: the handle, when it is closed and nobody is in it.
    private func takeForFreeLocked() -> Handle? {
        guard closed, users == 0, let l = handle else { return nil }
        handle = nil
        return l
    }

    private func freeLater(_ h: Handle) {
        let free = self.free
        // The queue's block owns the handle; nothing on main reads it again.
        nonisolated(unsafe) let handle = h
        queue.async { free(handle) }
    }
}

private let sharedFreeQueue = DispatchQueue(label: "domovoi.awaycall.free", qos: .utility, attributes: .concurrent)
