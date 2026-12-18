# Contributing

Thank you for your interest in improving Nox. Nox is open-source under the
[Apache License Version 2.0](http://www.apache.org/licenses/LICENSE-2.0) and welcomes contributions in the form of bug reports, feature requests, and pull requests.

Nox is hosted on [GitHub](https://github.com/wntrblm/nox).

If you use AI to contribute, read our [AI policy](https://github.com/wntrblm/nox/blob/main/AI_POLICY.md).

## Support and issues

Use the [GitHub issue chooser](https://github.com/wntrblm/nox/issues/new/choose)
to report a bug, request a feature, or find the invitation to the Winterbloom
Discord server. For general questions, ask in the `#nox` channel.

## Pull requests

* File an issue before you start work, so the maintainers can discuss your
  approach.
* Don't open a duplicate PR unless you explain why yours is better.
* Update documentation and tests if relevant.
* Ensure your changes pass Nox's tests and lint suites before pushing.

## Running tests

Nox runs its own tests. With uv, you can run:

```console
uv run --script noxfile.py -s tests-3.12
uv run --script noxfile.py -s lint
uv run --script noxfile.py -l
```

This uses the released Nox to run the sessions. The sessions test the Nox in
your checkout. If you already have Nox installed, replace
`uv run --script noxfile.py` with `nox`.

Run the tests relevant to your changes. CI checks all supported
platforms and requires 100% combined coverage.

## Getting a sticker

If you've contributed to Nox, you can get a cute little Nox sticker. Reach out to Thea at me@thea.codes to request one.

## Getting paid

Contributions to Nox can be expensed through [our Open Collective](https://opencollective.com/python-nox). The maintainers will let you know when and for how much you can expense contributions, but always feel free to ask.
