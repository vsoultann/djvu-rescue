"""Run the built program on a folder of encrypted samples and check what comes out.
Usage: python tests/smoke_exe.py path\\to\\djvu-rescue.exe"""
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import samples  # noqa: E402

exe = os.path.abspath(sys.argv[1])
folder = os.path.abspath("smoke")
shutil.rmtree(folder, ignore_errors=True)
os.makedirs(os.path.join(folder, "sub"))


def put(name, data):
    with open(os.path.join(folder, name + ".ygvb"), "wb") as f:
        f.write(samples.encrypt(data))


put("report.pdf", samples.make_pdf(True))
put("sub/letter.docx", samples.make_docx())
samples.make_dxf(os.path.join(folder, "plan.dxf"))
conv = shutil.which("dxf2dwg")
subprocess.run([conv, "--as", "r2000", "-y", "-o", os.path.join(folder, "plan.dwg"), os.path.join(folder, "plan.dxf")],
               capture_output=True, check=True)
with open(os.path.join(folder, "plan.dwg"), "rb") as f:
    put("plan.dwg", f.read())
os.remove(os.path.join(folder, "plan.dwg"))
os.remove(os.path.join(folder, "plan.dxf"))

# hide the converter from PATH: the program must use the copy bundled inside it
env = dict(os.environ, PATH=os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if "libredwg" not in p.lower()))
run = subprocess.run([exe, "--no-pause", folder], capture_output=True, text=True, env=env, timeout=600)
print(run.stdout, run.stderr)
out = os.path.join(folder, "Recovered files")
want = ["report.pdf", os.path.join("sub", "letter.docx"), "plan.dwg", "plan.dxf", "recovery report.txt"]
missing = [w for w in want if not os.path.isfile(os.path.join(out, w))]
if run.returncode or missing:
    sys.exit(f"smoke test failed: exit {run.returncode}, missing {missing}")
with open(os.path.join(out, "plan.dwg"), "rb") as f:
    assert f.read(6) == b"AC1015", "the DWG copy is not an AutoCAD 2000 drawing"
print("smoke test passed")
