Stopped on 26 November 2026 at 21:13 after 3 episodes. The check `notice_shown` counted `NotificationRecord` lines of
`dumpsys notification` about 0.3 s after a repost under the same tag, and the service lists a record twice while an
update is still enqueued (count 2 in `up-000-retry-k2`, 1 at the end of the same episode). The check was changed to
count active notification keys (`cmd notification list`) one second after the last post; the immediate dump count is
kept as `notice_shown_dump`. The stage was restarted from episode 0 in `runs/userpath`. These records are kept.
