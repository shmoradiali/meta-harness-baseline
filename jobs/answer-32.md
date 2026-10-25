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


Let \(\Lambda\) be the Leech lattice, characterized up to isometry as the unique positive-definite even unimodular lattice of rank \(24\) with no vector of squared norm \(2\). Write \((x,y)\) for its integer-valued bilinear form. Here even means \((x,x)\in2\mathbb Z\) for every \(x\in\Lambda\), and unimodular means that a Gram matrix in a lattice basis has determinant \(1\). Let \(G\) be the full group of linear isometries preserving \(\Lambda\), and put \(D=\Lambda/4\Lambda\).

For a function \(f:D\to\mathbb C\), define its normalized Fourier transform by
\[
(\mathcal Ff)(\bar y)=2^{-24}\sum_{\bar x\in D}\exp\!\bigl(-\pi i(x,y)/2\bigr)f(\bar x),
\]
where \(i=\sqrt{-1}\) and \(x,y\in\Lambda\) represent \(\bar x,\bar y\). The summand is independent of these representatives.

Let \(V\) be the complex vector space of all such functions satisfying:
1. \(f(g\bar x)=f(\bar x)\) for every \(g\in G\) and \(\bar x\in D\);
2. \(f(\bar x)=0\) whenever \((x,x)\) is not divisible by \(8\), a condition independent of the representative;
3. \(\mathcal Ff=f\).

What is the exact value of \(\dim_{\mathbb C}V\)?
