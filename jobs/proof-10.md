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


For a positive integer \(n\), write \([n]=\{1,\ldots,n\}\). A total Boolean function on \(n\) coordinates is a map \(f:\{0,1\}^n\to\{0,1\}\). For \(x\in\{0,1\}^n\) and \(B\subseteq[n]\), let \(x^B\) be obtained from \(x\) by replacing \(x_i\) with \(1-x_i\) for every \(i\in B\), leaving the other coordinates unchanged. Define \(\operatorname{bs}(f,x)\) to be the largest integer \(m\geq 0\) for which there are pairwise disjoint nonempty subsets \(B_1,\ldots,B_m\subseteq[n]\) satisfying \(f(x^{B_j})\neq f(x)\) for every \(j\), and put \(\operatorname{bs}(f)=\max_x\operatorname{bs}(f,x)\). Let \(A_f\) be the real matrix indexed by \(\{0,1\}^n\), with entry \(1\) at \((x,y)\) if \(x\) and \(y\) differ in exactly one coordinate and \(f(x)\neq f(y)\), and entry \(0\) otherwise. Define \(\lambda(f)\) to be the largest eigenvalue of \(A_f\). There exists a real constant \(C>0\) such that, for every positive integer \(n\) and every total Boolean function \(f:\{0,1\}^n\to\{0,1\}\),
\[
\operatorname{bs}(f)\leq C\lambda(f)^2.
\]
