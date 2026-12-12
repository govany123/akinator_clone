# Gemini Knowledge Verification Workflow

1. Open the game and click **🧠 المراجعة**.
2. Click **تصدير لـ Gemini** and save the JSON batch.
3. Give Gemini the exported JSON and ask it to follow the `instructions` field exactly.
4. Ask Gemini to return a JSON object containing a `results` array. Each result must retain its original `proposal_id`.
5. Save the response as a JSON file.
6. In the Knowledge Review window, click **استيراد نتائج Gemini**.
7. Inspect the verdict, explanation, and source list for each proposal.
8. Approve only when the evidence is convincing. Reject incorrect proposals. Leave uncertain or ambiguous proposals pending.

Gemini is an assistant reviewer, not an authority. Its verdicts never update trusted weights automatically.
