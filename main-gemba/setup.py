"""The test modules, conftest.py and this file sit beside the runtime modules; the board wheel ships only the runtime ones."""
from setuptools import setup
from setuptools.command.build_py import build_py


class RuntimeModulesOnly(build_py):
    def find_package_modules(self, package, package_dir):
        return [m for m in super().find_package_modules(package, package_dir) if not m[1].startswith("test_") and m[1] not in ("setup", "conftest")]


setup(cmdclass={"build_py": RuntimeModulesOnly})
