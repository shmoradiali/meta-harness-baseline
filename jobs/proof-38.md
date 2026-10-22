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


Let \(\mathbb S^3=\{(z,w)\in\mathbb C^2:|z|^2+|w|^2=1\}\), let \(\langle\cdot,\cdot\rangle\) be the real Euclidean inner product on \(\mathbb C^2=\mathbb R^4\), and define \(J(z,w)=(iz,iw)\). For real parameters \(\kappa>0\) and \(\tau\neq0\), define a Riemannian metric on \(\mathbb S^3\) by
\[
g_{\kappa,\tau,x}(U,V)=\frac4\kappa\left(\langle U,V\rangle+\left(\frac{4\tau^2}{\kappa}-1\right)\langle U,Jx\rangle\langle V,Jx\rangle\right),\qquad U,V\in T_x\mathbb S^3.
\]
For a Euclidean unit vector \(v\in\mathbb R^4\), define the open hemisphere \(\mathcal H_v=\{x\in\mathbb S^3:\langle x,v\rangle>0\}\). If \(\Sigma\) is a smooth embedded surface admitting a smooth global \(g_{\kappa,\tau}\)-unit normal \(N\), define its mean curvature by
\[
H_\Sigma=\frac12\operatorname{tr}_{g_{\kappa,\tau}|_{T\Sigma}}\mathrm{II}_N,\qquad \mathrm{II}_N(X,Y)=g_{\kappa,\tau}(\nabla_XY,N),
\]
where \(\nabla\) is the Levi-Civita connection of \(g_{\kappa,\tau}\). For every pair of real parameters \(\kappa>0\), \(\tau\neq0\) with \(\kappa\neq4\tau^2\), every smooth connected compact embedded surface \(\Sigma\subset\mathbb S^3\) without boundary, admitting such a global normal and having constant \(H_\Sigma\), is diffeomorphic to \(\mathbb S^2=\{y\in\mathbb R^3:|y|=1\}\) whenever \(\Sigma\subset\mathcal H_v\) for some Euclidean unit vector \(v\).
