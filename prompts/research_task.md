A harness for mathematical research (a program that drives large language models to write
complete, rigorous solutions to research problems), emphasizing the following abilities:
1. Long, persistent reasoning on hard open problems, lasting at least 12 hours.
2. Model diversity: using models from different companies, and how doing so makes problem solving
   more successful.
3. Cost optimization: fewer tokens, faster solving and small memory use, without sacrificing the
   ability to solve problems.

Informal mathematics only. The models write their proofs in natural language (English, with LaTeX
formulas), and a model judge checks each proof. No formal proof is involved: no Lean, Coq or
Isabelle, and no proof assistant or formal proof checker. A method that depends on formal proofs is
relevant only for an idea that carries over to informal proofs.

Strong base models. The harness drives the strongest models available for mathematical reasoning:
OpenAI's GPT-6 (through the Codex CLI), with Anthropic's Claude Opus 5.5 as a second model. Harness
designs made for weaker math models, such as Gemini, may not suit them: what helps a weak model,
and what only wastes a strong model's time and tokens, can differ. Take into account how strong
the models were that a method was built and tested with.
