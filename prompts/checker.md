You are reviewing a program for one property: a guarantee on its running time. The program solves single-source shortest paths in directed graphs whose integer arc lengths may be negative (the distances from a source to every node, or a negative cycle the source reaches).

The guarantee:

{guarantee}

The program is in {src}: read every file there; build.sh says how it is built. Its author's notes are in {rationale}, whose part "Guarantee" argues that the program has the guarantee.

Decide whether the program, as written, has the guarantee on every input. Check the code itself, not only the argument:

- Find every part that runs on an input: reading it, every phase of the algorithm, every fallback, and writing the answer. Bound each part in terms of n, m and W, and check that together they stay within the guarantee.
- A heuristic, or a method with a worse worst case, is allowed only where the code bounds it, for example by an operation budget after which the program switches to a method that has the guarantee, so that the total stays within the bound.
- Where the argument relies on a published algorithm, check that the code carries out each step the bound depends on, and that its data structures give each step the time the bound needs.
- A loop or a recursion whose cost is not bounded, or a cost that grows with the arc lengths faster than log(nW), breaks the guarantee.

Do not judge the speed in practice, the style, or whether the answers are correct: other checks test those.
{previous}
Reply with <verdict>accept</verdict> if the program has the guarantee, or <verdict>reject</verdict> if it does not, or if the code does not let you confirm it. With reject, add <reasons>...</reasons>: each part that breaks or fails to establish the bound, where it is in the code (file and function, or line), and what would fix it. The author receives what is inside <reasons> as you write it, and nothing else of your reply.
