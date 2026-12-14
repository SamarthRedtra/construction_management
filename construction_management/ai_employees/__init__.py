"""AI employees: bots that do a repetitive job in Raven (ask, check, follow up, escalate, report).

- base.AIEmployee: what every AI employee implements (settings, schedule, steps, status).
- registry: the employees on this site, from the ``ai_employees`` hook of any app; one scheduler entry runs them all.
- raven: posting, replying, mentioning and DMs as a bot.
- questions: ask people in Raven, read their replies, judge whether the answer explains anything,
  ask again once, remind once, escalate to the CEO's DM, and close it when explained or resolved.
- activity: one timeline of what every AI employee did (for Claude and for audit).
"""
