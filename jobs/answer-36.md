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


Let \(n\) be a sufficiently large even positive integer. All graphs considered are finite, simple, undirected, and have no isolated vertices. Define \(W_5\) to be the graph obtained from a cycle on four vertices by adding one vertex adjacent to all four cycle vertices. A graph is \(W_5\)-free if it contains no subgraph isomorphic to \(W_5\), whether induced or not.

For a graph \(G\), let \(A(G)\) be its adjacency matrix, whose entries are \(1\) for adjacent vertex pairs and \(0\) otherwise, and let \(\rho(G)\) be its largest eigenvalue. Among all \(W_5\)-free graphs with exactly \(n^2+n+1\) edges, choose any graph \(G_n\) maximizing \(\rho(G)\).

With \(x\) an indeterminate, determine the characteristic polynomial
\[
P_n(x)=\det(xI_{|V(G_n)|}-A(G_n))
\]
as an explicit expression in \(n\) and \(x\), where \(|V(G_n)|\) is the number of vertices and \(I_r\) is the \(r\times r\) identity matrix.