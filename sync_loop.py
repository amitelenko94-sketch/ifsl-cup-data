"""
IFSL data sync — one link of a never-ending chain of workflow runs.

Why this exists: GitHub fires our scheduled runs rarely and unpredictably (on 2026-12-02 none at all
from 16:08 until the next day noon), and a run that lands while NBA games are live gets no stats
(Yahoo hides the matchup stats table during games). So the data doesn't depend on GitHub's timing:

  * fixed collections at 08:05, 09:05, 10:05, 11:05, 13:05 and 16:05 Israel time, every day;
  * a run waits for the next one and never just ends: before GitHub's time limit it starts a follow-up
    run (workflow_dispatch with resume=wait/retry) that carries on — a chain that runs 24/7;
  * the 30-minute schedule is only a backup that restarts the chain if it ever breaks
    (a run that starts that way collects right away when the data is old, except during the night games).

If games are still live during a collection (stats hidden), it retries every 20 minutes.
Times are Israel local time (Asia/Jerusalem), so daylight-saving changes don't shift them.

A collection = cup_scrape.py + drafts_scrape.py + trades_scrape.py, then commit the data files.
"""
import datetime
import json
import os
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
IL = ZoneInfo("Asia/Jerusalem")
MAX_SECONDS = int(5.6 * 3600)                    # stay under the job's timeout (6 h) — then a follow-up run continues
PAUSE = 20 * 60                                  # between collections while games are still live
# fixed collections (Israel time): every morning hour after the night's games, plus 13:05 and 16:05 because Yahoo
# sometimes finishes its weekly totals hours later (2026-11-23: Sunday's games were missing from 11:00 until ~15:00)
MORNING = [(8, 5), (9, 5), (10, 5), (11, 5), (13, 5), (16, 5)]
STALE_MINUTES = 75                               # a fresh start collects right away only if the data is older than this
NIGHT_FROM = 1                                   # …and not between 01:00 and the first morning collection (games are live)
LIVE_FLAG = os.path.join(HERE, "live_mode.flag")
CONTINUE_FLAG = os.path.join(HERE, "continue.flag")

start = time.time()


def now_il():
    return datetime.datetime.now(IL)


def sh(cmd):
    print(f"$ {cmd}", flush=True)
    return subprocess.run(cmd, shell=True, cwd=HERE).returncode


def commit():
    sh('git config user.name "github-actions[bot]"')
    sh('git config user.email "41898282+github-actions[bot]@users.noreply.github.com"')
    sh("git fetch -q origin main && git reset -q origin/main")   # build on the newest main
    sh("git add cup-data.json drafts-data.json trades-data.json")
    if subprocess.run("git diff --cached --quiet", shell=True, cwd=HERE).returncode == 0:
        print("No changes", flush=True)
        return
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    sh(f'git commit -q -m "Update data {stamp}"')
    if sh("git push -q") != 0:   # someone pushed meanwhile — rebase on it and try once more
        sh("git pull -q --rebase origin main && git push -q")


def run_pass():
    """One full collection + commit. Returns True if games were live (stats hidden) during it."""
    if os.path.exists(LIVE_FLAG):
        os.remove(LIVE_FLAG)
    print(f"--- collecting ({now_il():%H:%M} Israel)", flush=True)
    sh("python cup_scrape.py")
    sh("python drafts_scrape.py")
    sh("python trades_scrape.py")
    commit()
    return os.path.exists(LIVE_FLAG)


def seconds_left():
    return MAX_SECONDS - (time.time() - start)


def sleep_or_hand_over(seconds, why, resume):
    """Sleep. If that would run past the time limit: sleep what's left of this run, then ask for a
    follow-up run and stop (the follow-up sleeps the rest — never a chain of instant runs).
    resume = what the follow-up does first: "retry" = collect right away, "wait" = keep waiting."""
    budget = seconds_left() - 600
    if seconds > budget:
        print(f"{why}: waiting {int(max(budget, 0) // 60)} min, then a follow-up run continues", flush=True)
        time.sleep(max(budget, 0))
        with open(CONTINUE_FLAG, "w") as f:
            f.write(resume)
        sys.exit(0)
    print(f"{why}: waiting {int(seconds // 60)} min", flush=True)
    time.sleep(seconds)


def collect():
    live = run_pass()
    while live:   # games still on — try again in a bit (a follow-up run collects right away: "retry")
        sleep_or_hand_over(PAUSE, "Games still live", "retry")
        live = run_pass()


def morning_times(day):
    return [datetime.datetime(day.year, day.month, day.day, h, m, tzinfo=IL) for h, m in MORNING]


def next_collection():
    now = now_il()
    for t in morning_times(now) + morning_times(now + datetime.timedelta(days=1)):
        if t > now:
            return t


def data_age_minutes():
    try:
        with open(os.path.join(HERE, "cup-data.json"), encoding="utf-8") as f:
            upd = json.load(f)["updated"]
        upd = datetime.datetime.strptime(upd, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
        return (datetime.datetime.now(datetime.timezone.utc) - upd).total_seconds() / 60
    except Exception as e:
        print(f"Could not read the data age ({e})", flush=True)
        return 10 ** 6


def main():
    resume = os.environ.get("RESUME", "")
    now = now_il()
    age = data_age_minutes()
    if resume == "retry":
        collect()                                   # the previous run was waiting for live games to end
    elif resume == "wait":
        pass                                        # a follow-up of a waiting run: keep waiting
    elif age >= STALE_MINUTES and not (NIGHT_FROM <= now.hour and now < morning_times(now)[0]):
        collect()                                   # a fresh start (schedule/push/manual) with old data
    else:
        print(f"No collection now (data is {int(age)} min old, {now:%H:%M} Israel)", flush=True)
    # then never stop: wait for each fixed collection, handing over to follow-up runs before the time limit
    while True:
        t = next_collection()
        sleep_or_hand_over((t - now_il()).total_seconds(), f"Next collection at {t:%a %H:%M} Israel", "wait")
        collect()


if __name__ == "__main__":
    main()
