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


Work in the Euclidean plane \(\mathbb R^2\) with its standard metric. Set
\[
\delta=\frac{1}{500000},\qquad u(x,y)=\frac{480x+31y}{481},\qquad v(x,y)=\frac{-31x+480y}{481}.
\]
Consider the three conics
\[
\begin{aligned}
Q_0:&\quad x^2-\frac{25}{3}xy+\frac{600}{29}y^2-\frac{15}{2}x-\frac{2975}{29}y+\frac{25}{2}=0,\\
Q_1:&\quad y^2-\delta^2(x+\frac34)^2+\delta^4=0,\\
Q_2:&\quad v(x,y)^2-\delta^2(u(x,y)-\frac{297}{323})^2+\delta^4=0.
\end{aligned}
\]
A real circle means a locus
\[
C_{a,b,r}:\quad (x-a)^2+(y-b)^2=r^2,
\qquad a,b\in\mathbb R,\quad r>0.
\]
Tangency to a conic means that the circle and the conic share a point in \(\mathbb R^2\) at which their tangent lines coincide. Count each distinct circle once, without orientation or algebraic multiplicity and regardless of the choice of contact points. What is the exact number of real circles simultaneously tangent to \(Q_0,Q_1,Q_2\)?