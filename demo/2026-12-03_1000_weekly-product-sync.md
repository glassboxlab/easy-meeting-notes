---
date: 2026-12-03
start: "10:00"
end: "10:32"
duration_minutes: 32
app: Zoom
title: "Weekly product sync"
attendees: ["Maya Chen", "Daniel Okafor", "Priya Nair"]
---

# 2026-12-03 10:00 Weekly product sync (32 min)

## Notes

### Summary
- The new onboarding flow cut sign-up drop-off from 41% to 29% in the two-week test.
- Export to CSV is the most requested feature in support tickets this month.
- The mobile release slips one week because of a crash on older Android phones.

### Decisions
- Ship the new onboarding flow to everyone on Monday.
- CSV export goes into the January plan ahead of dark mode.

### Action items
- [ ] Me: write the release note for the onboarding change (due 2026-12-07)
- [ ] Daniel Okafor: find the cause of the Android crash and report on Thursday (due 2026-12-10)
- [ ] Priya Nair: size the CSV export work (due 2026-12-09)
- [x] Maya Chen: share the test numbers with the sales team

### Open questions
- Do we keep the old onboarding flow as a fallback for a month?

## Transcript

**[00:00:04] Maya Chen:** Okay, let's start. First item is the onboarding test, which finished on Friday.

**[00:00:12] Me:** The short version is that it worked. Drop-off during sign-up went from forty-one percent to twenty-nine.

**[00:00:24] Daniel Okafor:** That's bigger than I expected. Was it the shorter form or the progress bar?

**[00:00:31] Me:** Mostly the shorter form. People who saw only the progress bar behaved about the same as before.

**[00:00:43] Priya Nair:** Then I'd ship it to everyone. I don't see a reason to keep testing.

**[00:00:50] Maya Chen:** Agreed. Monday, so support has a full week with it. Can you write the release note?

**[00:00:57] Me:** Yes, I'll have it by the seventh.

**[00:01:04] Daniel Okafor:** On mobile, the crash is on Android 9 and 10 only. It happens when the camera permission is denied during sign-up.

**[00:01:15] Maya Chen:** So that's why the release slips a week?

**[00:01:18] Daniel Okafor:** Yes. I'd rather fix it properly than ship with a workaround. I'll know the cause by Thursday.

**[00:01:27] Priya Nair:** Last thing: CSV export is the top request in support tickets this month. I can size it by Tuesday.

**[00:01:35] Maya Chen:** Good. If the size is reasonable, it goes into January ahead of dark mode.

**[00:01:41] Me:** One open question: do we keep the old onboarding flow around as a fallback for a month?

**[00:01:47] Maya Chen:** Let's decide that next week, once we see the first numbers.
