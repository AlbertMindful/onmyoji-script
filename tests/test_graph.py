import pytest
from onmyoji.graph import Graph, find_shortest_path

@pytest.fixture
def graph():
    return { 
        (1, 2): 0, (1, 3): 0, 
        (2, 1): 0, (2, 4): 0,
        (3, 4): 0, (4, 1): 0, 
        (4, 2): 0, (6, 5): 0,
    }

@pytest.mark.parametrize(
    "start, target",
    [
        (1, 5), 
        (5, 6),
        (6, 1),
    ]
)
def test_find_shortest_path_return_none_when_path_not_found(
        graph, 
        start, 
        target,
):
    assert find_shortest_path(Graph(graph), start, target) is None

@pytest.mark.parametrize(
    "start, target",
    [
        (1, 1),
        (2, 2),
    ]
)
def test_find_shortest_path_return_node_itself_when_a2a(graph, start, target):
    result = find_shortest_path(Graph(graph), start, target)
    assert result and len(result) == 1 and result[0] == start

@pytest.mark.parametrize(
    "start, target, shortest_path",
    [
        (1, 4, [1, 2, 4]),
        (2, 3, [2, 1, 3]),
        (3, 2, [3, 4, 2]),
        (2, 4, [2, 4])
    ]
)
def test_find_shortest_path_return_shortest_path_when_exsiting_path_a2b(graph, start, target, shortest_path):
    result = find_shortest_path(Graph(graph), start, target)
    assert result == shortest_path
