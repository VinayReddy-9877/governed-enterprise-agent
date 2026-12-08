import pytest

from ops_agent.db import Store
from ops_agent.runtime import Runtime
from ops_agent.seed import seed


@pytest.fixture(scope='module')
def store(tmp_path_factory):
    db = Store(tmp_path_factory.mktemp('ops') / 'test.db', b't' * 32)
    seed(db)
    return db


@pytest.fixture(scope='module')
def runtime(store):
    rt = Runtime(store)
    yield rt
    rt.close()
