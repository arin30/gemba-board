from contextlib import closing
import subprocess
import threading

from gemba import jobs
from gemba.work.ledger import Ledger


def recorded(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite")._connect()) as db:
        return {run["job"]: run["result"] for run in jobs.last_runs(db)}


def test_a_board_whose_jobs_did_not_run_yet_has_no_last_run(tmp_path):
    Ledger(tmp_path / "work.sqlite")
    assert recorded(tmp_path) == {}


def test_each_run_replaces_the_last_run_of_its_job(tmp_path):
    Ledger(tmp_path / "work.sqlite")
    calls = []
    assert jobs.run_job(tmp_path, "http://localhost:8080", "count", lambda data, origin: calls.append(origin)) == "ok"
    assert calls == ["http://localhost:8080"] and recorded(tmp_path) == {"count": "ok"}

    def broken(data, origin):
        raise ValueError("no answer from the node")

    jobs.run_job(tmp_path, "http://localhost:8080", "count", broken)
    assert recorded(tmp_path) == {"count": "failed: ValueError: no answer from the node"}
    # The owner gets one alert for the job that fails. It closes when the job works again.
    with closing(Ledger(tmp_path / "work.sqlite")._connect()) as db:
        assert [row[0] for row in db.execute("SELECT key FROM factory_alerts WHERE closed_at IS NULL")] == ["job/count"]
    jobs.run_job(tmp_path, "http://localhost:8080", "count", lambda data, origin: None)
    with closing(Ledger(tmp_path / "work.sqlite")._connect()) as db:
        assert db.execute("SELECT key FROM factory_alerts WHERE closed_at IS NULL").fetchall() == []


def test_a_job_that_fails_does_not_stop_the_other_job_and_each_runs_again_at_its_time(tmp_path):
    Ledger(tmp_path / "work.sqlite")
    stop, ran, clock = threading.Event(), [], [0]

    def fails(data, origin):
        ran.append("fails")
        raise SystemExit("held")

    def works(data, origin):
        ran.append("works")
        clock[0] += 60  # one minute passes in each run of this job
        if ran.count("works") == 3:
            stop.set()

    # "fails" is due each 120 seconds and "works" each 60 seconds.
    jobs.run_until(stop, tmp_path, "http://localhost:8080", jobs=(("fails", 120, fails), ("works", 60, works)),
                   clock=lambda: clock[0])

    assert ran == ["fails", "works", "works", "fails", "works"]
    assert recorded(tmp_path) == {"fails": "failed: SystemExit: held", "works": "ok"}


def test_the_update_check_records_that_the_repository_has_a_newer_version(tmp_path):
    def git(folder, *words):
        subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com", *words],
                       check=True, capture_output=True)

    repository, board, data = tmp_path / "repository", tmp_path / "board", tmp_path / "data"
    repository.mkdir(), data.mkdir()
    git(repository, "init", "-q")
    git(repository, "commit", "-q", "--allow-empty", "-m", "first")
    git(tmp_path, "clone", "-q", str(repository), str(board))

    jobs.update_check_step(data, "", folder=board)
    assert not jobs.update_waits(data)

    git(repository, "commit", "-q", "--allow-empty", "-m", "second")
    jobs.update_check_step(data, "", folder=board)
    assert jobs.update_waits(data)

    # A folder that is not a git clone, such as the Docker image, has no update to show.
    jobs.update_check_step(data, "", folder=data)
    assert not jobs.update_waits(data)
