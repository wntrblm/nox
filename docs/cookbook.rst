The Nox Cookbook
================

The What?
---------

A lot of people and a lot of projects use Nox for their python automation powers.

Some of these sessions are the classic "run pytest and linting", some are more unique and more interesting!

The Nox cookbook is a collection of these sessions.

Nox is super easy to get started with, and super powerful right out of the box. But when things get complex or you want to chain together some more powerful tasks, often the only examples can be found hunting around GitHub for novel sessions.

The kind of sessions that make you think "I didn't know you could do that!"

This cookbook is intended to be a centralized, community-driven repository of awesome Nox sessions to act as a source of inspiration and a reference guide for Nox's users. If you're doing something cool with Nox, why not add your session here?


Contributing a Session
----------------------

Anyone can contribute sessions to the cookbook. However, there are a few guiding principles you should keep in mind:

* Your session should be interesting or unique, it should do something out of the ordinary or otherwise interesting.
* You should explain briefly what it does and why it's interesting.

For general advice on how to contribute to Nox see our :doc:`CONTRIBUTING` guide

Recipes
-------

Instant Dev Environment
^^^^^^^^^^^^^^^^^^^^^^^

A common sticking point in contributing to python projects (especially for beginners) is the problem of wrangling virtual environments and installing dependencies.

Enter the ``dev`` nox session:

.. code-block:: python

    import nox


    # It's a good idea to keep your dev session out of the default list
    # so it's not run twice accidentally
    @nox.session(default=False)
    def dev(session: nox.Session) -> None:
        """
        Set up a python development environment for the project at ".venv".
        """

        session.install("virtualenv")

        session.run("virtualenv", ".venv", silent=True)

        # Use the venv's interpreter to install the project along with
        # all its dev dependencies, this ensures it's installed in the right way
        session.run(".venv/bin/pip", "install", "-e", ".[dev]", external=True)

With this, a user can simply run ``nox -s dev`` and have their entire environment set up automatically!


The Auto-Release
^^^^^^^^^^^^^^^^

Releasing a new version of an open source project can be a real pain, with lots of intricate steps. Tools like `Bump My Version <https://github.com/callowayproject/bump-my-version>`_ really help here.

Even more so with a sprinkling of Nox:

.. code-block:: python

    import argparse
    import nox

    @nox.session
    def release(session: nox.Session) -> None:
        """
        Kicks off an automated release process by creating and pushing a new tag.

        Invokes bump-my-version with the posarg selecting the version part.

        Usage:
        $ nox -s release -- [major|minor|patch]
        """
        parser = argparse.ArgumentParser(description="Release a semver version.")
        parser.add_argument(
            "version",
            type=str,
            nargs=1,
            help="The type of semver release to make.",
            choices={"major", "minor", "patch"},
        )
        args: argparse.Namespace = parser.parse_args(args=session.posargs)
        version: str = args.version.pop()

        # If we get here, we should be good to go
        # Let's do a final check for safety
        confirm = input(
            f"You are about to bump the {version!r} version. Are you sure? [y/n]: "
        )

        # Abort on anything other than 'y'
        if confirm.lower().strip() != "y":
            session.error(f"You said no when prompted to bump the {version!r} version.")


        session.install("bump-my-version")

        session.log(f"Bumping the {version!r} version")
        session.run("bump-my-version", "bump", version)

        session.log("Pushing the new tag")
        session.run("git", "push", external=True)
        session.run("git", "push", "--tags", external=True)

Now a simple ``nox -s release -- patch`` will automate your release (provided you have Bump My Version set up to change your files). This is especially powerful if you have a CI/CD pipeline set up!


Using a lockfile
^^^^^^^^^^^^^^^^

If you use a tool like ``uv`` to lock your dependencies, you can use that inside a nox session. Here's an example:

.. code-block:: python

    @nox.session(venv_backend="uv")
    def tests(session: nox.Session) -> None:
        """
        Run the unit and regular tests.
        """
        session.run_install(
            "uv",
            "sync",
            "--extra=test",
            "--no-default-groups",
            f"--python={session.virtualenv.location}",
            env={"UV_PROJECT_ENVIRONMENT": session.virtualenv.location},
        )
        session.run("pytest", *session.posargs)


Here we run ``uv sync`` on the nox virtual environment. Other useful flags might include ``--locked`` (validate lockfile is up-to-date) and ``--inexact`` (will allow you to install other packages as well).

The `nox-uv <https://github.com/dantebben/nox-uv>`_ package can be used to reduce the boilerplate needed to ``uv sync`` specific dependency groups or extras into the nox virtual environment.
By default, ``nox-uv`` also validates that the lockfile is up-to-date.

.. code-block:: python

    #!/usr/bin/env -S uv run --script --quiet

    # /// script
    # dependencies = ["nox", "nox-uv"]
    # ///

    import nox
    import nox_uv

    nox.options.default_venv_backend = "uv"

    @nox_uv.session(
        python=["3.10", "3.11", "3.12", "3.13"],
        uv_groups=["test"],
    )
    def test(s: nox.Session) -> None:
        """`uv sync` main dependencies and the `test` dependency group."""
        s.run("python", "-m", "pytest")

    @nox_uv.session(uv_groups=["type_check"])
    def type_check(s: nox.Session) -> None:
        """`uv sync` main dependencies and the `type_check` dependency group."""
        s.run("mypy", "src")

    @nox_uv.session(uv_only_groups=["lint"])
    def lint(s: nox.Session) -> None:
        """`uv sync` only the `lint` dependency group."""
        s.run("ruff", "check", ".")
        s.run("ruff", "format", "--check", ".")


    if __name__ == "__main__":
        nox.main()


Testing on every supported Python
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The ``Programming Language :: Python :: 3.X`` trove classifiers in
``pyproject.toml`` already list every Python your project supports.
:func:`nox.project.python_versions` reads them, so the session matrix follows
the classifiers without a second copy of the list. If the project also has a
``Programming Language :: Python :: Free Threading`` classifier, the
non-experimental free-threaded builds (``3.14t`` and newer) are added too:

.. code-block:: toml

    [project]
    classifiers = [
      "Programming Language :: Python :: 3.12",
      "Programming Language :: Python :: 3.13",
      "Programming Language :: Python :: 3.14",
      "Programming Language :: Python :: 3.15",
      "Programming Language :: Python :: Free Threading :: 3 - Stable",
    ]

.. code-block:: python

    import nox

    PYPROJECT = nox.project.load_toml("pyproject.toml")
    # ["3.12", "3.13", "3.14", "3.14t, "3.15", "3.15t"]
    ALL_PYTHON = nox.project.python_versions(PYPROJECT)


    @nox.session(python=ALL_PYTHON)
    def tests(session: nox.Session) -> None:
        session.install("-e.", "pytest")
        session.run("pytest")

Pass ``free_threaded=False`` to leave the free-threaded builds out, or
``free_threaded=True`` to add them without the classifier. 3.13t is never
added automatically, as free threading was experimental in 3.13.


Combining coverage across Python versions
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Code paths can vary between Python versions, so measuring each test run separately
and then combining the data gives a more accurate coverage report. The important
parts are to remove stale data before the matrix starts, give every run a unique
data file, and combine the files only after every test session finishes:

.. code-block:: python

    import nox

    PYPROJECT = nox.project.load_toml("pyproject.toml")
    PYTHON_VERSIONS = nox.project.python_versions(PYPROJECT)


    @nox.session(default=False)
    def coverage_erase(session: nox.Session) -> None:
        """Remove data left by an earlier coverage run."""
        session.install("coverage[toml]")
        session.run("coverage", "erase")


    @nox.session(
        python=PYTHON_VERSIONS,
        default=False,
        requires=["coverage_erase"],
    )
    def tests(session: nox.Session) -> None:
        """Measure tests independently for each supported Python version."""
        session.install("coverage[toml]", "--group=test", ".")
        session.run(
            "coverage",
            "run",
            "-m",
            "pytest",
            *session.posargs,
            env={"COVERAGE_FILE": f".coverage.{session.python}"},
        )


    @nox.session(requires=["tests"])
    def coverage_report(session: nox.Session) -> None:
        """Combine the per-version data and display one report."""
        session.install("coverage[toml]")
        session.run("coverage", "combine")
        session.run("coverage", "report", "--show-missing")

Running ``nox`` selects ``coverage_report`` by default; its requirements run
cleanup first and then every parametrized test session. ``coverage combine``
writes the combined ``.coverage`` data file and removes the per-version files it
consumed.
Keep the phases sequential so cleanup and reporting cannot race with the test
sessions. Projects that use subprocesses or pytest-xdist should also enable
Coverage.py's `parallel mode <https://coverage.readthedocs.io/en/latest/config.html#run-parallel>`_.


Resuming a batch after an interruption
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

What if Nox stops after a timesheet calculation finishes but before the
next session checks the totals? A notification lasts for one invocation.
Keep the receipt and result outside ``.nox`` so you can resume later.

Here ``resume`` reads the saved revision, runs the worker only for pending
work and passes the revision to ``verify`` with ``session.notify()``.
For your own worker, adapt the receipt, work and status commands and the
expected totals.

.. code-block:: python

    import json
    import sys

    import nox


    def read_json(session: nox.Session, *args: str) -> dict:
        output = session.run(sys.executable, "-EBS", *args, external=True, silent=True)
        if output is None:
            session.skip("Commands disabled by --install-only")
        return json.loads(output)


    @nox.session(python=False, default=False)
    def resume(session: nox.Session) -> None:
        """Finish the approved batch in this directory."""
        receipt = read_json(session, "-m", "first_worker", "receipt")
        revision = receipt["revision"]
        if session.posargs and session.posargs != [revision]:
            session.error("This directory holds a different batch")
        if receipt["state"] == "pending":
            session.run(
                sys.executable, "-EBS", "run_batch.py", "work", revision, external=True
            )
        elif receipt["state"] != "succeeded":
            session.error(f"Check the saved batch before continuing: {receipt['state']}")
        session.notify("verify", posargs=[revision])


    @nox.session(python=False, default=False)
    def verify(session: nox.Session) -> None:
        """Check the saved timesheet without running the worker."""
        if len(session.posargs) != 1:
            session.error("Pass one revision after --")
        revision = session.posargs[0]
        report = read_json(session, "run_batch.py", "status", revision)
        expected = {"duplicates": 1, "minutes": 75, "totalCents": 13500}
        if report["revision"] != revision or report.get("result") != expected:
            session.error(f"Unexpected or incomplete timesheet for {revision}")
        session.log(f"Verified timesheet {revision}")

To try this unchanged, download and verify the `sample timesheet worker
<https://github.com/primitivesystemsdev/examples/releases/tag/python-batch-0e1ad15e>`_.
Use Bash or Zsh on macOS or Linux with Python 3.11 or later and SQLite.
Extract the ZIP into a new private directory. Save the code above as
``noxfile.py`` beside ``run_batch.py`` and change to that directory.
Review ``first_worker/model.py``, then prepare and approve the sample once.

.. code-block:: console

    $ revision=$(python3 -EBS run_batch.py prepare)
    $ echo "$revision"
    $ python3 -EBS run_batch.py approve "$revision"

Save the revision. Once the state is ``pending``, close the terminal.
From the same directory, run ``nox -s resume`` twice, one run at a time.
The first run calculates and verifies 75 minutes. The second only verifies.
To check a particular batch, use ``nox -s verify -- REVISION``.

Select ``resume`` alone so the notification supplies the arguments to
``verify``. Leave ``--parallel`` and ``--no-dependencies`` off. A calculation
interrupted before it saves its result can run again.


Generating a matrix with GitHub Actions
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Nox knows what sessions it needs to run. Why not tell GitHub Actions what jobs to run dynamically? Using the ``--json`` flag and a bit of json processing, it's easy:

.. code-block:: yaml

    jobs:
      generate-jobs:
        runs-on: ubuntu-latest
        outputs:
          session: ${{ steps.set-matrix.outputs.session }}
        steps:
        - uses: actions/checkout@v3
        - uses: wntrblm/nox@main
        - id: set-matrix
          shell: bash
          run: echo session=$(nox --json -l | jq -c '[.[].session]') | tee --append $GITHUB_OUTPUT
      checks:
        name: Session ${{ matrix.session }}
        needs: [generate-jobs]
        runs-on: ubuntu-latest
        strategy:
          fail-fast: false
          matrix:
            session: ${{ fromJson(needs.generate-jobs.outputs.session) }}
        steps:
        - uses: actions/checkout@v3
        - uses: wntrblm/nox@main
        - run: nox -s "${{ matrix.session }}"
