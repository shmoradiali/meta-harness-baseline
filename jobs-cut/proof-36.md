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


Let \(B^8=\{x\in\mathbb{R}^8:\|x\|_2\leq 1\}\). A full-rank lattice in \(\mathbb{R}^8\) is a set \(\Lambda=A\mathbb{Z}^8\), where \(A\) is an invertible real \(8\times 8\) matrix. Define its packing radius and covering radius by
\[
r(\Lambda)=\frac12\min_{v\in\Lambda\setminus\{0\}}\|v\|_2,
\qquad
R(\Lambda)=\sup_{x\in\mathbb{R}^8}\inf_{v\in\Lambda}\|x-v\|_2.
\]
Define the lattice packing-covering constant by
\[
\gamma^*(B^8)=\inf_{\Lambda\text{ a full-rank lattice in }\mathbb{R}^8}\frac{R(\Lambda)}{r(\Lambda)}.
\]
Then \(\gamma^*(B^8)=\sqrt{2}\).
