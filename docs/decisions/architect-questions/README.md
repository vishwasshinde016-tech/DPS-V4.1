# Questions for the CTS developer and the architect

`DPS-questions-for-CTS-developer-and-architect.xlsx` lists every point where the CTS contract leaves a choice open
for DPS: 47 questions (38 for the CTS developer, 9 for the architect). 19 must be answered before go-live.

| Sheet | What |
|---|---|
| Read me | Why the sheet exists, how to fill it, the priority colours, an example row |
| Questions | One row per question: id, whom to ask, topic, the question, why we ask, what DPS does today, what goes wrong if the answer differs, priority, answer options, and the columns to fill |
| Round 2 - Pending | 17 follow-up questions sent 10 Dec 2026 (D1-D11 CTS developer, A1-A2 architect, U1-U4 UI team): question, why we ask, DPS suggestion, why it is better, and the columns to fill when answers arrive |
| Cleared by owner | Points DPS was unsure about and how they were cleared (by the owner or in the meeting of 09/12/2026) |
| Summary | Progress by priority for round 1, and by team for round 2 (counts update from the Status columns) |

Question ids: A = the job table and the job handshake, B = the callback (fields, formats, calls), C = access and
operations, R = amendments, monitoring, publishing and where DPS runs. The docs refer to them by id (for example A1, R3).

## Status (10 Dec 2026)

Round 1 is answered by the CTS developer: 22 answered and accepted, 2 agreed (closed by the owner), 14 need
follow-up (each points to its Round 2 question), and the 9 architect questions (R1-R9) are still open. All answers
come from the developer side; the architect may still comment on any of them.

## Using the sheet in the call

1. Share the **Questions** sheet. Go through it by priority: "1 - Must answer before go-live" first.
2. Read the question and "What DPS does today". Most answers are a choice from "Answer options".
3. Fill only the yellow columns: **Answer given**, **Comment (developer / architect)** and **Status** (Open,
   Answered, Agreed, Needs follow-up, Not in scope). Do not edit the other columns.
4. After the call, the DPS team fills **Follow-up for DPS** with the change each answer needs, and updates
   [../known-issues.md](../../operations/known-issues.md) (items K7-K13).
5. Keep the filled sheet in this folder under the same name, so the history stays in git.
