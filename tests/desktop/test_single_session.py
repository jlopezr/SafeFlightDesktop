import threading

from safeflight.config.single_session import SingleSession


def test_first_owner_wins_and_second_is_rejected():
    s, a, b = SingleSession(), object(), object()
    assert s.acquire(a)
    assert not s.acquire(b)
    assert s.acquire(a)  # re-acquiring by the owner is idempotent
    assert s.busy


def test_only_the_owner_can_release():
    s, a, b = SingleSession(), object(), object()
    s.acquire(a)
    s.release(b)
    assert s.busy and not s.acquire(b)
    s.release(a)
    assert not s.busy and s.acquire(b)


def test_concurrent_acquire_has_a_single_winner():
    s = SingleSession()
    owners = [object() for _ in range(32)]
    results = []
    barrier = threading.Barrier(len(owners))

    def claim(o):
        barrier.wait()
        results.append(s.acquire(o))

    threads = [threading.Thread(target=claim, args=(o,)) for o in owners]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 1
