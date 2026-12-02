from __future__ import annotations

import importlib.util
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / '__init__.py'
spec = importlib.util.spec_from_file_location('advanced_kanban_tested', MODULE)
ak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ak)


def test_repo_segments_reject_dot_and_dotdot():
    for repo in ('./repo', 'owner/.', '../repo', 'owner/..'):
        try:
            ak._build_spec({'wait_for': 'review', 'repo': repo, 'pr': 1})
        except ValueError as exc:
            assert 'repo must be owner/repo' in str(exc)
        else:
            raise AssertionError(f'accepted unsafe repo {repo!r}')


def test_repo_segments_allow_normal_dots_and_hyphens():
    spec = ak._build_spec({'wait_for': 'review', 'repo': 'owner.name/repo-name.v2', 'pr': 1})
    assert spec['repo'] == 'owner.name/repo-name.v2'
