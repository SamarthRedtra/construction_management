# AI employees: try it locally

An AI employee is a Raven bot that does a recurring job. It asks people, checks what they send, chases them, and asks "why?" when something looks wrong. If someone gives no answer or a vague one, it escalates the point to the CEO's personal Raven chat, and it reports to the CEO. You see and control everything from Claude.

The first one is the **DPR Assistant**. Every evening it asks each site engineer for the daily site report.

## 1. One-time setup

1. Update and migrate the local site, then start it:
   ```
   cd ~/skada_bench
   bench --site skada.local migrate
   bench start                      # http://skada.local:8002
   ```
2. **Pick one project** that has no Material Issue today. Under **Project Team**, add one row with **Role = Engineer** and an Employee whose **User ID** is a test user you can log in as (the "engineer"). The project's Raven channel is created if it is missing.
3. **Set up the DPR Assistant.** Open Desk → **DPR Bot Settings** and set:
   - **Enabled** ✔ and **Pilot mode** ✔;
   - **Pilot projects**: only your project;
   - **CEO users**: you.

   Keep the default times: 17:00 ask, 18:30 and 20:00 reminders, 21:00 CEO report.
4. **Connect Claude to the local ERP.** Install `~/Downloads/MRG-AI-ERP-for-Claude.mcpb` in Claude Desktop. Set the ERP address to `http://skada.local:8002`, and the API key and secret of a local user that has the **AI Assistant User** role and the **CEO** role (or System Manager). Claude should now list the `ai_employee_*` tools.

## 2. Test run (about 10 minutes, no waiting for the clock)

| Step | You do | You should see |
|---|---|---|
| 1. Ask | Tell Claude: *"Run the DPR Assistant step ask for project 1188"* (use your project ID). | In the project's Raven channel, the bot tags the engineer and posts a link to the site report form. |
| 2. Submit | Log in as the engineer (incognito window). In Raven, open the link and fill labour = 8 and work done; leave material empty and add no photos. Submit. | The bot replies "Received". It asks: *"What did the team work on without using material?"* and warns that there are no photos. |
| 3. Vague answer | As the engineer, use **Reply** on the bot's question message in Raven, and send `ok`. A plain message in the channel is not read as an answer. | The bot says this does not explain it and asks once more for the specific reason. |
| 4. CEO report | Tell Claude: *"Run the DPR Assistant step ceo_report"*. | You get 2 personal Raven messages from the bot: the daily summary, then **"Not explained"**, with the question, the "ok" answer, why it is not enough and a link. The site channel is told the point went to management. |
| 5. Late answer | As the engineer, reply to any of the bot's messages about the question: `Cleaning and scaffolding on level 2 before tomorrow's insulation`. | You get a personal message: **"Now explained"**. |
| 6. Report in Claude | Use the **AI team report** prompt (+ menu), or ask *"what did the AI employees do today and what is not explained?"* | The bots, today's numbers, the open points, and a timeline with Raven links. |
| 7. Close a point (instead of step 5) | Tell Claude: *"Close that question, note: spoke to the engineer"*. | The question is Resolved. The bot posts your note in the project channel. |

The CEO report goes out once a day. When you run it yourself, it escalates every unexplained point at once. On the automatic schedule, a question asked less than 1 hour before 21:00 waits for the next day's report.

**Reset to test again today:** in Desk, delete today's **Site Daily Report** for the project and the **DPR Bot Daily Summary** for today. If you also want to clear the questions, delete the project's **AI Employee Question** rows.

## 3. Let it run on its own

```
bench --site skada.local enable-scheduler     # with bench start running
```

With the scheduler on, the bot checks every 5 minutes and acts at the times in the settings: it asks, reminds (and on the last reminder tags the coordinator), reminds once on open questions, and sends the CEO report followed by what was not explained. To test this without waiting until evening, set the times a few minutes ahead in **DPR Bot Settings**. When you are done, run `bench --site skada.local disable-scheduler`.

Push notifications are off on a developer-mode site. Open Raven to see the messages.

## 4. Where everything is recorded

| What | Where |
|---|---|
| Each site's report, its checks and the answers | **Site Daily Report** (and the `/site-report/<name>` form) |
| Every question asked, its answer and its status (Open → Not Clear → Escalated → Answered or Resolved) | **AI Employee Question** |
| Everything every bot did | **AI Employee Activity** (kept 180 days) |
| What the CEO received each day | **DPR Bot Daily Summary** |

In Claude, use these tools:
- `ai_employees`, `ai_employee_questions` and `ai_employee_activity` to read;
- `ai_employee_run` and `ai_employee_resolve` to act. Claude asks before it uses these two;
- `dpr_status`, `site_daily_reports` and `dpr_bot_settings` for the DPR Assistant itself.

## 5. Adding the next AI employee (for developers)

1. Create a Single settings DocType with at least `enabled` and `bot` (a Raven Bot with `is_ai_bot = 0`).
2. Subclass `construction_management.ai_employees.base.AIEmployee` and set `key`, `title`, `description`, `settings_doctype` and `steps`. Implement:
   - `tick(now)`: what to do at this moment; it must be idempotent;
   - `run(step, day, project)`;
   - `status(day)`;
   - `escalation_recipients()`;
   - `on_answer(question)` if you mirror answers onto your own records.
3. Use the shared pieces instead of writing your own:
   - `ai_employees.raven` to post, reply, DM and mention;
   - `ai_employees.questions` for the whole question lifecycle: `ask`, Raven replies picked up automatically, `remind`, `escalate` and `send_escalation`, `resolve`;
   - `ai_employees.activity.log` for the timeline.
4. Register the class in `hooks.py`:
   ```python
   ai_employees = ["construction_management.dpr_bot.employee.DPRAssistant", "your.module.YourBot"]
   ```
   The 5-minute scheduler and the Claude tools then cover the new bot automatically. Only settings that are specific to the bot need their own Claude tool.

`construction_management/dpr_bot/` is the worked example.
