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


For every commutative integral domain $D$ with identity $1\ne 0$ that is coherent and has Krull dimension $1$, its integral closure in its fraction field is a Pr\"ufer domain. Here coherence means that every finitely generated ideal $I$ of $D$ is finitely presented as a $D$-module: there are nonnegative integers $m,n$ and an exact sequence $D^m\to D^n\to I\to 0$. Krull dimension is the supremum of the lengths of strictly increasing chains of prime ideals. Writing $K=\operatorname{Frac}(D)$, the integral closure is $B=\{x\in K:x^s+a_{s-1}x^{s-1}+\cdots+a_0=0\text{ for some integer }s\geq 1\text{ and }a_0,\ldots,a_{s-1}\in D\}$. A fractional ideal of $B$ means a $B$-submodule $J\subseteq K$ such that $bJ\subseteq B$ for some nonzero $b\in B$. The domain $B$ is Pr\"ufer if every nonzero finitely generated ideal $L\subseteq B$ is invertible, meaning that there exists a fractional ideal $J$ of $B$ with $LJ=B$, where $LJ$ consists of the finite sums of products of elements of $L$ and $J$.
