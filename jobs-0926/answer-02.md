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


Work in Euclidean \(\mathbb R^3\). A tetrahedron is nondegenerate when its four vertices are affinely independent, and it is regular when its six edge lengths have a common positive value.

For a nondegenerate tetrahedron \(T=ABCD\), let \(\theta_{XY}\in(0,\pi)\) be the interior dihedral angle along an edge \(XY\). If \(Z\) is a vertex not on that edge, denote by \((XY)_Z\) the one of the two internal trisecting planes through \(XY\) adjacent to the face \(XYZ\): its angular distance from that face, measured inside the interior dihedral wedge, is \(\theta_{XY}/3\). Define the Morley tetrahedron \(\mathcal M(T)=A'B'C'D'\) by
\[
\begin{aligned}
A'&=(BC)_D\cap(CD)_B\cap(DB)_C,\\
B'&=(AC)_D\cap(CD)_A\cap(DA)_C,\\
C'&=(AB)_D\cap(BD)_A\cap(DA)_B,\\
D'&=(AB)_C\cap(BC)_A\cap(CA)_B.
\end{aligned}
\]
Each displayed intersection consists of a single point.

Identify two tetrahedra when a similarity \(x\mapsto rQx+t\), where \(r>0\), \(Q\) is an orthogonal real \(3\times3\) matrix, and \(t\in\mathbb R^3\), maps the vertex set of one onto that of the other; vertex labels are ignored.

Determine the number of similarity classes of nondegenerate, nonregular tetrahedra \(T\) such that \(\mathcal M(T)\) is regular and some Euclidean isometry other than the identity maps the vertex set of \(T\) onto itself.