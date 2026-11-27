<!-- Every agent reads this at the top of its prompt. Cover what everyone must know:
1. Define a **goal**, possibly with contraints.
2. Make it clear what takes **precedence**, the natural language goal definition, the evaluator, or an external judge.
3. If an external judge is the final standard, you may explicitly **allow agents to revise `GOAL.md`** if futher information invalidates them.
4. If there is an evaluator, define submission and metrics specification.
5. Practical knowledge: data, environments, commands, pitfalls.
6. Rules: what agents must never do, how to use the shared machine.
7. Message formats for typical important messages.
The board holds the details; keep this file to what every agent needs before its first search.
Variables: {{name}} {{root}} {{workspace}}
Contents in this tag are comments, not sent to agents. -->

<!-- define your goal here -->

<!-- allow modifying GOAL.md -->
This section (the goal) is loaded from `.substrate/GOAL.md`, and will be shown to all new agents as an introduction. If any information here gets invalidated by what you find later on, update `GOAL.md` so new comers are not misled. KEEP THIS FILE SHORT. Only edit GOAL.md in order to correct misleading information. Don't make it longer. Don't add new information; and do NOT write any of the following into GOAL.md; they should go into the board:
- information easily invalidated or outdated, e.g. current status;
- change histories, records, messured metrics, partial conclusions;
- coordination;
- notes from the human (the human already sends notes to anyone that needs to know).
