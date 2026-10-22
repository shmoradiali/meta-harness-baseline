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


A nondegenerate real affine conic is a nonempty set \(C=\{(x,y)\in\mathbb R^2:Q(x,y)=0\}\), where \(Q(x,y)=ax^2+bxy+cy^2+dx+ey+f\) has degree two and the matrix \(\begin{pmatrix}a&b/2&d/2\\b/2&c&e/2\\d/2&e/2&f\end{pmatrix}\) is invertible. A real circle is a set \(S(s,t,r)=\{(x,y)\in\mathbb R^2:(x-s)^2+(y-t)^2=r\}\), where \(s,t\in\mathbb R\) and \(r>0\). Such a circle is tangent to \(C\) if there is a point \(p=(x,y)\in S(s,t,r)\cap C\) at which the nonzero vectors \((x-s,y-t)\) and \(\nabla Q(p)\) are linearly dependent. For three conics \(C_1,C_2,C_3\), let \(\mathcal T(C_1,C_2,C_3)\) be the set of distinct real circles tangent to each of them, counting a circle only once regardless of its contact points. For every triple of pairwise distinct nondegenerate real affine conics \(C_1,C_2,C_3\) for which \(\mathcal T(C_1,C_2,C_3)\) is finite, one has \(\lvert\mathcal T(C_1,C_2,C_3)\rvert\leq136\).
