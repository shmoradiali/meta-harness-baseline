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


Equip complex projective space \(\mathbb{P}^n(\mathbb{C})\) with its Fubini--Study symplectic form \(\omega_{\mathrm{FS}}\). Call a closed connected symplectic six-manifold symplectically rational if it can be related to \((\mathbb{P}^3(\mathbb{C}),\omega_{\mathrm{FS}})\) by a finite sequence of symplectic blow-ups along closed embedded symplectic submanifolds of real codimension at least four, symplectic blow-downs inverse to such blow-ups, and symplectic deformations. Here a symplectic deformation is a smooth one-parameter family of symplectic forms on a fixed closed smooth manifold, and symplectomorphic manifolds may be identified throughout the sequence. There exists a smooth hypersurface \(X\subset\mathbb{P}^4(\mathbb{C})\) defined by a homogeneous polynomial of degree three for which \((X,\omega_{\mathrm{FS}}|_X)\) is symplectically rational.
