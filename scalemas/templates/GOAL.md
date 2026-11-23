<!-- The task, as every agent will read it at the top of its prompt. Replace this file's contents. Cover:
- The goal, and what counts as progress: the score or the deliverable, and who or what judges it.
- Requirement for submissions, metrics, whether agents are allowed to modify the evaluator, if the project has one.
- Where things are: data, existing code and tools, earlier results, documents worth reading.
- Practical knowledge: environments, commands, pitfalls.
- Rules: what agents must never do, how much of the shared machine an agent may use.
The board will hold the details; keep this file to what every agent needs before its first search.
Variables: {{name}} {{root}} {{workspace}}
Contents in this tag are comments, not sent to agents. -->

The evaluator is a project tool that approximates the goal. If you find it diverging from the goal, you can improve the evaluator without changing its command (which can be found in `{{root}}/.substrate/config.yaml`), with a message on board (the rules of changing shared tools apply).