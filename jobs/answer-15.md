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


Let \(\mathbb F_2=\{0,1\}\) be the field with arithmetic modulo \(2\). Let \(V\) be the vector space of all matrices \(A=(a_{ij})\in\mathbb F_2^{5\times6}\) satisfying \(a_{ij}=0\) whenever \(2\leq i\leq5\) and \(5\leq j\leq6\), with all other entries unrestricted. What is the largest possible dimension over \(\mathbb F_2\) of a linear subspace \(C\subseteq V\) such that every nonzero matrix in \(C\) has rank at least \(3\), with rank computed over \(\mathbb F_2\)?
