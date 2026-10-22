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


Let \((M,J,g)\) be a compact connected complex manifold of complex dimension \(n\geq1\), equipped with a Hermitian metric, and set \(\omega(X,Y)=g(JX,Y)\). For a connection \(D\), use the torsion and curvature conventions
\[
T^D(X,Y)=D_XY-D_YX-[X,Y],\qquad R^D(X,Y)Z=D_XD_YZ-D_YD_XZ-D_{[X,Y]}Z.
\]
The Chern connection \(\nabla^C\) is the unique connection preserving \(g\) and \(J\) whose torsion satisfies \(T^C(X,\overline Y)=0\) for vectors \(X,Y\) of type \((1,0)\). The Bismut connection \(\nabla^b\) is the unique connection preserving \(g\) and \(J\) for which \(g(T^b(X,Y),Z)\) is alternating in the real tangent vectors \(X,Y,Z\).

Extend \(g\) complex bilinearly. In any local frame \(e_1,\ldots,e_n\) of the \(i\)-eigenbundle \(T^{1,0}M\) of \(J\) satisfying \(g(e_i,\overline e_j)=\delta_{ij}\), define
\[
T^C(e_s,e_t)=\sum_{k=1}^n T^k_{st}e_k,\qquad B_{i\bar j}=\sum_{s,t=1}^n T^j_{st}\overline{T^i_{st}}.
\]
The rank of this Hermitian matrix is independent of the chosen unitary frame.

Determine the least positive integer \(n\) for which such a manifold and metric can simultaneously satisfy
\[
d(\omega^{n-1})=0,\qquad \nabla^bT^b=0,\qquad \operatorname{rank}B=n\text{ at every point},\qquad R^C\not\equiv0.
\]
Here \(\omega^{n-1}\) is the wedge product of \(n-1\) copies of \(\omega\), with \(\omega^0=1\). Return only the integer.