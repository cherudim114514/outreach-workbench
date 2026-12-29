"""Check both distributables without running an installer."""
import hashlib
import sys
from pathlib import Path
from zipfile import ZipFile


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def check(setup, trial, archive):
    runtime_archive = archive / "开发信群发独立程序/dist/OutreachWorkbench-Setup-0.1.7.exe"
    with ZipFile(runtime_archive) as runtime:
        expected_runtime = {item: sha256(runtime.read(item)) for item in runtime.namelist()
                            if item.startswith("runtime/")}
    version = Path(__file__).resolve().parents[1]
    expected_app = {item.relative_to(version).as_posix(): sha256(item.read_bytes())
                    for item in (version / "outreach").rglob("*")
                    if item.is_file() and item.suffix in {".py", ".js", ".html", ".css", ".csv"}}
    expected_app["start.py"] = sha256((version / "packaging/start.py").read_bytes())
    native = {"Component-licenses.txt", "OutreachWorkbench.exe", "WorkbenchWindow.exe", "WebView2Loader.dll",
              "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll", "WebView2-LICENSE.txt",
              "WebView2-NOTICE.txt"}
    launchers = []
    for executable, extra in [(setup, set()), (trial, {"outreach/_full_trial"})]:
        with ZipFile(executable) as package:
            entries = package.namelist()
            expected = expected_runtime | expected_app
            assert len(entries) == len(set(entries)), "Duplicate package entries"
            assert set(entries) == set(expected) | native | extra, "Unexpected package inventory"
            assert all(sha256(package.read(name)) == checksum for name, checksum in expected.items())
            if extra:
                assert package.read("outreach/_full_trial").strip() == b"0.1.12"
            launchers.append(sha256(package.read("OutreachWorkbench.exe")))
            print(executable.name, "payload entries", len(entries), "SHA256", sha256(executable.read_bytes()))
    assert launchers[0] != launchers[1], "Trial launcher must force offline mode"


if __name__ == "__main__":
    check(*(Path(arg) for arg in sys.argv[1:]))
