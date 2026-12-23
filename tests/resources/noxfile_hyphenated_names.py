import nox


@nox.session(python=False)
@nox.parametrize("resolution", ["highest", "lowest-direct"])
def tests(session: nox.Session, resolution: str) -> None:
    print(f"ran {resolution}")
