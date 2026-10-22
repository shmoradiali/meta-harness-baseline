You are given the task of solving an open problem. 
You are to really attempt a solution to this problem, regardless of the fact it is open. 
Don't worry about claiming a solution to an open problem, I will verify everything you do.
Put the final answer you find within \\boxed{}.

## Execution environment
You have shell commands, Python 3 (`python` and `python3`), Node.js (`node`), and
SageMath 9.5 (`sage`). Python includes NumPy, SciPy, SymPy, NetworkX, pandas,
scikit-learn, gmpy2, and Z3. Use `sage -c '...'` for Sage expressions, or
`sage -python script.py` with `from sage.all import *` for Sage-enabled Python.
Sage uses its own Python interpreter; it is not imported from the regular Python venv.

There is no public internet access or web search. Do not try to access websites,
remote APIs, or install packages. `/work` is your writable working directory and starts empty. Installed libraries can be read elsewhere.
The main challenge is mathematical reasoning. Therefore, the tools might not even be necessary.
Use them only if you think they will help you solve the problem.

You are scored on whether or not you get the final answer correct.
If you cannot find a solution, make a best guess and explain your reasoning. If your guess is correct, you will get full credit.


Let $\Omega\subset\mathbb R^2$ range over bounded open convex domains whose boundaries are $C^\infty$ simple closed curves with strictly positive curvature. Starting from $\Gamma_0=\partial\Omega$, let $(\Gamma_t)_{0\leq t<T}$ evolve by curve shortening: the inward normal velocity equals the curvature, where curvature is the magnitude of the derivative of the unit tangent with respect to arclength. This flow shrinks to a single point $p\in\Omega$ at its finite extinction time $T$.

Define its arrival time $U:\overline\Omega\to[0,T]$ by setting $U(x)$ equal to the unique time $t$ for which $x\in\Gamma_t$ when $x\neq p$, and setting $U(p)=T$. In particular, $U=0$ on $\partial\Omega$. For a positive integer $m$, say that $U$ is $C^m$ near $p$ if there is an open Euclidean ball $B_r(p)\subset\Omega$ on which all partial derivatives of $U$ of total order at most $m$ exist and are continuous.

Determine the least positive integer $m$ for which there exists such a domain $\Omega$ whose arrival time is not $C^m$ near its extinction point. Return only the integer.