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


For every integer $d\ge 2$ and every finite simple undirected graph $G=(V,E)$ in which every vertex has degree $d$, there exists a signing $\sigma:E\to\{-1,1\}$ such that every eigenvalue $\lambda$ of the real symmetric signed adjacency matrix $A_\sigma$ satisfies $|\lambda|\le 2\sqrt{d-1}$. Here a signing assigns one of the two indicated signs to each edge, and the matrix $A_\sigma$, indexed by $V$, is defined by $(A_\sigma)_{uv}=\sigma(\{u,v\})$ when $\{u,v\}\in E$ and $(A_\sigma)_{uv}=0$ otherwise, including when $u=v$.
