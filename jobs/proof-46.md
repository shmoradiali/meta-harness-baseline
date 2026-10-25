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


Let \(M\) be any compact connected smooth surface without boundary, let \(g\) be any smooth Riemannian metric on \(M\), and let \(X:S^1\times[0,\infty)\to M\) be smooth, where \(S^1=\mathbb{R}/2\pi\mathbb{Z}\). Suppose that \(X_t=X(\cdot,t)\) is an embedding for every \(t\geq0\) and that its image evolves by curve shortening flow:
\[
(\partial_tX)^\perp=\nabla_TT,
\]
where \(T\) is the unit tangent to \(X_t\), \(\nabla\) is the Levi-Civita connection of \(g\), and \(\perp\) denotes orthogonal projection onto the normal line to the curve inside \(TM\). Then the limiting closed geodesic is unique in the following sense. Whenever smooth regular closed geodesics \(c_1,c_2:S^1\to M\), sequences \(t_j^{(1)},t_j^{(2)}\to\infty\), and diffeomorphisms \(\phi_j^{(1)},\phi_j^{(2)}:S^1\to S^1\) satisfy
\[
X_{t_j^{(a)}}\circ\phi_j^{(a)}\longrightarrow c_a
\quad\text{in }C^\infty(S^1,M),\qquad a\in\{1,2\},
\]
one has \(c_1(S^1)=c_2(S^1)\). Here a smooth regular closed geodesic means a smooth immersion whose unit tangent \(T_c\) satisfies \(\nabla_{T_c}T_c=0\).
