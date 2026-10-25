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


For each real $t>2$, let $\mathcal P_t$ be the class of all Borel probability distributions $P$ on $\mathbb R$ with finite second moment whose mean $\mu_P=\mathbb E_P[X]$ satisfies
\[
|\mu_P|\le e^{t^2},\qquad \mathbb E_P[(X-\mu_P)^2]\le1.
\]
Consider the following protocols using $n$ independent samples $X_1,\ldots,X_n$ from an unknown $P\in\mathcal P_t$. A public random variable $U$, uniform on $[0,1]$, is independent of all samples. The protocol specifies jointly Borel measurable maps $q_i:[0,1]\times\mathbb R\to\{0,1\}$ and a Borel measurable decoder $D:[0,1]\times\{0,1\}^n\to\mathbb R$. These maps may depend on $t$ but not on $P$. Every query $x\mapsto q_i(U,x)$ is fixed before any sample or message is observed. The decoder receives only $U$ and the bits $Y_i=q_i(U,X_i)$ and returns $\widehat\mu=D(U,Y_1,\ldots,Y_n)$.

Let $N(t)$ be the smallest positive integer $n$ for which such a protocol satisfies
\[
\sup_{P\in\mathcal P_t}\Pr\{|\widehat\mu-\mu_P|>t^{-1}\}\le t^{-1},
\]
where probability includes both the samples and $U$. Using natural logarithms, define
\[
\alpha=\lim_{t\to\infty}\frac{\log N(t)}{\log t},\qquad
\beta=\lim_{t\to\infty}\frac{\log N(t)-\alpha\log t}{\log\log t}.
\]
Determine the ordered pair $(\alpha,\beta)$.
