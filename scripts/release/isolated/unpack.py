from pathlib import Path
import tempfile,sys,os,zipfile,json,io,traceback
os.umask(0o077)
assert os.geteuid()!=0
with tempfile.TemporaryDirectory(dir="/dev/shm",prefix="w6-dr-") as path:
    root=Path(path)
    try:
        size=int(sys.stdin.buffer.readline())
        assert 0<size<50_000_000
        with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read(size))) as z:
            assert all((root/n).resolve().is_relative_to(root) for n in z.namelist())
            z.extractall(root)
        sys.path[:0]=[path,"/opt/ruiyi/runtime"]
        os.chdir(root)
        os.environ.update(HOME=path,TMPDIR=path,PYTHONPATH=path)
        import dr_host
        dr_host.main(root)
    except Exception as error:
        stack=traceback.extract_tb(error.__traceback__)
        info=dict(kind=type(error).__name__,at=[(Path(t.filename).name,t.name,t.lineno) for t in stack[-9:]],
               code=getattr(error,"sqlstate",None) or getattr(error,"returncode",None))
        print(json.dumps(["host_error",info]),flush=True)
        sys.exit(1)
