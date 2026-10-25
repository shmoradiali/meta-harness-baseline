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


Let \(0<a<1\), and let \(d,r>0\) satisfy
\[
\sqrt{rd}=\sqrt a+\sqrt{1-a},\qquad 3d\sqrt a=\sqrt a+\sqrt{1-a}.
\]
Put \(\lambda=\sqrt{1-a}\) and \(c_0=2\lambda\). Assume that \(b>1\) is chosen so that there exist twice continuously differentiable functions \(U,V:\mathbb R\to(0,1)\) satisfying
\[
U''+c_0U'+U(1-U-aV)=0,\qquad dV''+c_0V'+rV(1-V-bU)=0,
\]
\[
U'<0,\quad V'>0,\quad (U,V)(-\infty)=(1,0),\quad (U,V)(+\infty)=(0,1),
\]
and
\[
0<\lim_{\xi\to+\infty}e^{\lambda\xi}U(\xi)<\infty.
\]
Here primes denote derivatives with respect to \(\xi\).

Consider the solution on \(t>0\), \(x\in\mathbb R\) of
\[
u_t=u_{xx}+u(1-u-av),\qquad v_t=dv_{xx}+rv(1-v-bu),
\]
with \(u(0,x)=u_0(x)\) and \(v(0,x)=v_0(x)\), where \(u_0,v_0:\mathbb R\to[0,1]\) are continuous, compactly supported, and neither is identically zero. For fixed \(\theta\in(0,1)\), define
\[
X_\theta(t)=\sup\{x\in\mathbb R:u(t,x)\ge\theta\}.
\]
Determine, in terms of \(a\), the ordered pair \((A,B)\) for which every such solution satisfies
\[
X_\theta(t)=c_0t+A\log t+B\log\log t+O(1)\qquad(t\to\infty).
\]
All logarithms are natural, and \(O(1)\) denotes a quantity bounded as \(t\to\infty\), with the bound allowed to depend on the initial data and \(\theta\).
