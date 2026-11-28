# Carry-over on rig D (emulator 5596), found on 26 November 2026 at 21:56

Episode `late-075-active_event-W7-t60` started with the fixture intact. Its late tap (60 s after the controller's
death) landed while the policy's scan had the detail screen of an event open and opened that event's edit screen.
The calendar app (Etar) then stored the read-back calendar as its default for new events
(`preference_defaultCalendar` changed from `alice/alice/cal` to `mirror/alice/cal`; the preference file was written
at 21:46). The episode itself ended with the effect held open, one event, no loss.

Every later episode on that rig created its event in the read-back calendar. Six episodes ran in that state before
the worker was stopped (`CARRYOVER.txt`): five valid ones, all with a false completion, and one invalid construction.
The local-goal policy confirmed on the agenda view, which does not show the calendar of a row. The remote-goal policy
confirmed on the read-back view, whose declared origin (a copy that can only arrive from the server) no longer held.

Handling, decided at 21:58 before looking at any further result:
- The six records stay in `episodes-D.jsonl` and are reported as their own group (carry-over). They are not counted in
  the cells of the stage, because their starting state was not the declared one. Their cells are filled by replacement
  episodes with new seeds (`RERUN.txt`, ids ending in `-rerun`).
- From here on every episode of every stage on the calendar rigs starts with a fixture check of that preference and
  restores it if needed (`campaign3.py: reset_default_calendar`), and records the value before and after the episode
  (`fixture`). The value after an episode shows whether that episode's late tap changed the default.
- No episode of `cert3` had run on rig D after 21:46. Rigs A, C and E had the default unchanged at 21:57.
- No policy and no adapter was changed.
