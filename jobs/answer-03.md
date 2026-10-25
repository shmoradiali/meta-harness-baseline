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


Let \(B=\{x\in\mathbb R^3:x_1^2+x_2^2+x_3^2<1\}\), and let \(dS\) be the surface area measure induced by the Euclidean metric on \(\partial B\). Here \(C^\infty(\overline B)\) denotes restrictions of smooth functions defined on an open neighborhood of \(\overline B\), and boundary derivatives are evaluated by continuous limits from \(B\). For every nonzero real-valued \(v\in C^\infty(\overline B)\) satisfying \(\partial_{x_1}^2v+\partial_{x_2}^2v+\partial_{x_3}^2v=0\) in \(B\), define
\[
Z(v)=\{x\in\partial B:v(x)=\partial_{x_1}v(x)=\partial_{x_2}v(x)=\partial_{x_3}v(x)=0\}.
\]
Determine the supremum of \(\int_{Z(v)}dS\) over all functions \(v\) satisfying these conditions.
