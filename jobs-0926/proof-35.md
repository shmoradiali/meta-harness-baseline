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


Let \(\mathbb H^2\) be the complete simply connected hyperbolic plane of constant sectional curvature \(-1\), and equip \(X=\mathbb H^2\times\mathbb H^2\) with the product distance
\[
d_X((x_1,x_2),(y_1,y_2))=\sqrt{d_{\mathbb H^2}(x_1,y_1)^2+d_{\mathbb H^2}(x_2,y_2)^2}.
\]
For a finitely generated group \(G\), let \(d(G)\) denote the least number of generators of \(G\). For an isometric action of \(G\) on \(X\), define
\[
\operatorname{disp}_X(G)=\inf\{d_X(x,gx):x\in X,\ g\in G\setminus\{1\}\},
\]
with the infimum of the empty set equal to \(+\infty\). For a field \(K\), define \(\operatorname{cd}_K G\) to be the projective dimension of the trivial module \(K\) over the group algebra \(K[G]\), taking the value \(+\infty\) if no finite projective resolution exists.
For every positive integer \(n\), there exists a real number \(C_n\geq 0\) such that every finitely generated group \(G\) and every isometric action of \(G\) on \(X\) satisfy
\[
d(G)\leq n\ \text{ and }\ \operatorname{disp}_X(G)>C_n
\quad\Longrightarrow\quad
\operatorname{cd}_K G\leq 2\ \text{ for every field }K.
\]
