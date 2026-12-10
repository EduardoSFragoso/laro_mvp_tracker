from __future__ import annotations

import pytest

from laro.event.on_message import _split_track_args


@pytest.mark.parametrize(
    ('args', 'expected'),
    [
        ([], (None, None, False)),
        (['Serpente', 'Suprema'], ('Serpente Suprema', None, False)),
        (['Serpente', 'Suprema', '2035'], ('Serpente Suprema', '2035', False)),
        (['Serpente', 'Suprema', '20:35'], ('Serpente Suprema', '2035', False)),
        (['amon', 'ra', '0810'], ('amon ra', '0810', False)),
        (['atroce'], ('atroce', None, False)),
        (['Serpente', 'Suprema', 'solo'], ('Serpente Suprema', None, True)),
        (['Serpente', 'Suprema', '20:35', 'solo'], ('Serpente Suprema', '2035', True)),
        (['Serpente', 'Suprema', 'SOLO'], ('Serpente Suprema', None, True)),
        # Um MVP cujo nome termina em "solo": só conta como opção quando é a última palavra.
        (['MvP', 'Solo', '2035'], ('MvP Solo', '2035', False)),
    ],
)
def test_split_track_args(args: list[str], expected: tuple[str | None, str | None, bool]) -> None:
    assert _split_track_args(args) == expected
