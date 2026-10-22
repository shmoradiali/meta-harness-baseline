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


Let \(I=\{4,6,8,\dots\}\cup\{\infty\}\). For each finite \(m\in I\), set
\[
R_m=\sqrt{\frac{2\pi}{m\sin(2\pi/m)}},
\]
and let \(P_m\subset\mathbb R^2\) be the interior of the convex hull of the points
\[
R_m\bigl(\cos((2k+1)\pi/m),\sin((2k+1)\pi/m)\bigr),\qquad k=0,\dots,m-1.
\]
Set \(P_\infty=\{x\in\mathbb R^2:\|x\|_2<1\}\). Thus every member of this family is a centrally symmetric convex domain of area \(\pi\).

For any domain \(\Omega\) in this family, define
\[
F_\Omega(\xi)=\int_\Omega e^{i\xi\cdot x}\,dx,\qquad
\kappa(\Omega)=\inf\{\|\xi\|_2:\xi\in\mathbb R^2,\ F_\Omega(\xi)=0\},
\]
where \(dx\) is planar Lebesgue measure, the inner product and norm are Euclidean, and \(\inf\varnothing=+\infty\).

Determine the unique maximizing index \(m_*\in I\) satisfying
\[
\kappa(P_{m_*})=\sup_{m\in I}\kappa(P_m).
\]