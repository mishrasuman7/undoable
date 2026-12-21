import httpx
import pytest

from app.world import faults, github_world
from tests.fake_github import FakeGitHub


@pytest.fixture(autouse=True)
def _clear_faults():
    faults.clear()
    yield
    faults.clear()


@pytest.fixture()
def fake_github():
    fake = FakeGitHub()
    client = httpx.Client(transport=httpx.MockTransport(fake), base_url="https://api.github.com")
    github_world.configure(client=client, repo="o/r")
    yield fake
    github_world.configure(None, None)
