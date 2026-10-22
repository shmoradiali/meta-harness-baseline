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


Work over \(\mathbb C\). Let \(X=\mathbb P^5\), let \(p\in X\), and let \(\pi:\widetilde X=\operatorname{Bl}_pX\to X\) be the blow-up at \(p\), with exceptional divisor \(E\). Let \(\beta\in H_2(X;\mathbb Z)\) be the class of a line. Define \(\widetilde\beta\in H_2(\widetilde X;\mathbb Z)\) to be the class of the strict transform of a line avoiding \(p\); thus \(\pi_*\widetilde\beta=\beta\) and \(E\cdot\widetilde\beta=0\). Put \(H=c_1(\mathcal O_X(1))\), normalized by \(\int_XH^5=1\).

For a smooth projective complex variety \(Y\) and a curve class \(\alpha\), let \(\overline{\mathcal M}_{2,1}(Y,\alpha)\) denote the moduli stack of absolute stable maps \(f:(C,x_1)\to Y\), where \(C\) is a connected projective nodal curve of arithmetic genus \(2\), \(x_1\) is a smooth marked point, \(f_*[C]=\alpha\), and the automorphism group of the marked map is finite. Write \(\operatorname{ev}_1\) for evaluation at \(x_1\), and use the ordinary, unreduced virtual fundamental class from the standard deformation–obstruction theory of stable maps. Integrals are taken over the moduli stack, including the usual automorphism factors.

What is the exact rational value of
\[
\int_{[\overline{\mathcal M}_{2,1}(\widetilde X,\widetilde\beta)]^{\mathrm{vir}}}\operatorname{ev}_1^*\bigl(\pi^*(H^5)\bigr)
-
\int_{[\overline{\mathcal M}_{2,1}(X,\beta)]^{\mathrm{vir}}}\operatorname{ev}_1^*(H^5)?
\]