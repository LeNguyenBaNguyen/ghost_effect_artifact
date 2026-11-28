Complete first run of the stage (30 episodes, 26 November 2026, 21:13 to 22:42), kept and not used for the paper's
table. The harness left the notifications of earlier episodes on the device (two per episode: the expiry notice and
the "blocked by an expired action" notice). After about 25 episodes the shell package had 50 active notifications,
which is Android's limit per package, and the notification service dropped every further post
("Package has already posted or enqueued 50 notifications. Not showing more."). From then on `notice_shown` is 0:
13 of 30 episodes have one notice in the store, at least one post, and no notification on the device.
Every other check passed in all 30 episodes (`runs/summary3.json`, key `userpath.first_run`, written by `calendar/analyze3.py`).

The stage was run again from episode 0 in `runs/userpath` with one fixture added before each episode: the active
notifications of the shell package are cleared (`service call notification 1 s16 com.android.shell i32 0`), so each
effect starts with an empty notification list. Nothing else changed. The paper reports the cap as an observation.
