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


For an integer \(n\ge 3\) and a real number \(R>0\), let \(B_R^n=\{x\in\mathbb R^n:|x|<R\}\) have its Euclidean metric. If \((N,h)\) is a smooth compact Riemannian manifold without boundary, interpret \(W^{1,2}(B_R^n,N)\) using a smooth isometric embedding of \(N\) into a Euclidean space, and define the Dirichlet energy by
\[
E_h(u)=\frac12\int_{B_R^n}\sum_{i=1}^n h_{u(x)}(\partial_i u,\partial_i u)\,dx.
\]
Call \(u\) weakly harmonic if \(\left.\frac{d}{dt}\right|_{t=0}E_h(u_t)=0\) for every smooth field \(\Xi(x,p)\in T_pN\) whose support in the \(x\) variable is compactly contained in \(B_R^n\), where \(u_t(x)=\exp^h_{u(x)}(t\Xi(x,u(x)))\). Call \(u\) stationary if, in addition, \(\left.\frac{d}{dt}\right|_{t=0}E_h(u\circ\phi_t)=0\) for the local flow \(\phi_t\) of every vector field in \(C_c^\infty(B_R^n,\mathbb R^n)\). Define \(\operatorname{Sing}(u)\) to consist of those points \(x\in B_R^n\) for which there is no neighborhood \(V\subset B_R^n\) of \(x\) and no smooth map \(v:V\to N\) equal to \(u\) almost everywhere on \(V\). Write \(\dim_{\mathcal H}\) for Hausdorff dimension in the Euclidean metric.

For every integer \(n\ge 3\), every real number \(R>0\), every smooth compact Riemannian manifold \((N,h)\) without boundary, and every finite-energy stationary weakly harmonic map \(u\in W^{1,2}(B_R^n,N)\), one has
\[
\dim_{\mathcal H}\operatorname{Sing}(u)\le n-3.
\]
