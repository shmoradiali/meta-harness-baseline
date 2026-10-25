Try to prove the following statement. 
You are to really attempt to solve it, regardless of the fact it is open.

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


Let $F=(F(t))_{t\in\mathbb R}$ be any jointly measurable, stationary ergodic process with nonnegative, almost surely locally integrable sample paths and $a=\mathbb E F(0)\in(0,\infty)$. Let $B$ be any nonnegative service requirement with $b=\mathbb E B\in(0,\infty)$ and $ab<1$. For each $c>0$, conditional on the entire path of $F$, let arrivals on $\mathbb R$ form a Poisson process with intensity measure $F(ct)\,dt$. Give these arrivals independent service marks with law $B$, independent of the environment and the randomness generating arrivals. Writing the marked arrivals as $\{(T_i^{(c)},B_i^{(c)})\}_i$, define the stationary workload of a work-conserving single-server queue that processes one unit of work per unit of time by
\[
V_c(0)=\sup_{u\geq 0}\left\{\sum_{-u<T_i^{(c)}\leq 0}B_i^{(c)}-u\right\},\qquad w(c)=\mathbb E V_c(0)\in[0,\infty].
\]
For every pair of finite speeds $0<c_1\leq c_2$, one has $w(c_1)\geq w(c_2)$.
