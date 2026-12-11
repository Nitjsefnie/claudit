"""With CLAUDIT_NATIVE_COVERAGE=1, a gcc --coverage -O0 build."""
import os

from setuptools import setup
from setuptools.command.build_ext import build_ext


class BuildExt(build_ext):
    def build_extensions(self):
        if os.environ.get('CLAUDIT_NATIVE_COVERAGE') == '1':
            for extension in self.extensions:
                extension.extra_compile_args += ['--coverage', '-O0']
                extension.extra_link_args += ['--coverage']
        super().build_extensions()


setup(cmdclass={'build_ext': BuildExt})
