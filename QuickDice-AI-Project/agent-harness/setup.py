from setuptools import setup, find_namespace_packages

setup(
    name='cli-anything-quickdice', version='0.1.0',
    description='Private QuickDice core adapter; experimental, no ERP operations',
    packages=find_namespace_packages(include=['cli_anything.*']),
    install_requires=['click>=8,<9', 'prompt-toolkit>=3,<4'],
    python_requires='>=3.12',
    package_data={'cli_anything.quickdice': ['skills/*.md', 'README.md']},
    entry_points={'console_scripts': [
        'quickdice=cli_anything.quickdice.quickdice_cli:main',
        'cli-anything-quickdice=cli_anything.quickdice.quickdice_cli:main',
    ]},
)
