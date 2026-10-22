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


For a real number \(p\in(1,\infty)\) and a positive integer \(n\), equip \(\mathbb R^n\) with the distance
\[
d_p(x,y)=\biggl(\sum_{j=1}^{n}|x_j-y_j|^p\biggr)^{1/p}.
\]
A finite subset \(S\subset\mathbb R^n\) is equilateral if there exists a real number \(r>0\) such that \(d_p(x,y)=r\) for every two distinct points \(x,y\in S\). Determine exactly the set of exponents \(p\in(1,\infty)\) for which, for every positive integer \(n\), every equilateral subset of \((\mathbb R^n,d_p)\) has at most \(n+1\) elements. Give the parameter set in interval notation.