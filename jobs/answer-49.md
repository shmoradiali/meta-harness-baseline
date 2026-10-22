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


For positive integers \(c\le a\le b\), put \(m=c+a+b\) and partition \(E=\{1,\ldots,m\}\) into three parts of sizes \(c,a,b\). Let \(e_i\) be the \(i\)-th standard coordinate vector in \(\mathbb R^m\), and define \(P_{c,a,b}\subset\mathbb R^m\) to be the convex hull of all vectors \(e_i+e_j\) for which \(i\) and \(j\) belong to distinct parts. This is an integral polytope of dimension \(m-1\). For each integer \(q\ge0\), let \(L_{c,a,b}(q)\) be the number of points in \(qP_{c,a,b}\cap\mathbb Z^m\), where \(qP=\{qx:x\in P\}\). Define its Ehrhart numerator polynomial \(h^*_{c,a,b}(t)\) by the formal power-series identity
\[
\sum_{q=0}^{\infty}L_{c,a,b}(q)t^q=\frac{h^*_{c,a,b}(t)}{(1-t)^m}.
\]
What is the least positive integer \(c\) for which there exist integers \(a,b\) with \(c\le a\le b\) such that \(h^*_{c,a,b}(t)\) has a nonreal complex zero?