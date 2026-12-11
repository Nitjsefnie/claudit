"""With CLAUDIT_NATIVE_COVERAGE=1, a gcc --coverage -O0 build."""
import os

from setuptools import setup
from setuptools.command.build_ext import build_ext


def coverage_flags(environ=os.environ):
    if environ.get('CLAUDIT_NATIVE_COVERAGE') == '1':
        return ['--coverage', '-O0'], ['--coverage']
    return [], []


class BuildExt(build_ext):
    def build_extensions(self):
        compile_args, link_args = coverage_flags()
        for extension in self.extensions:
            extension.extra_compile_args += compile_args
            extension.extra_link_args += link_args
        super().build_extensions()


if __name__ == '__main__':
    setup(cmdclass={'build_ext': BuildExt})
