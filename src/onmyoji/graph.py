from collections import deque
from typing import Optional
from onmyoji.types.scene import Scene, SceneElement

class Graph:
    """M[a, b]表示a->b的边,是一个待点击的Template"""
    def __init__(self, graph: dict[tuple[Scene, Scene], SceneElement]):
        self.graph = graph

    def neighbors(self, node: Scene) -> list[Scene]:
        """返回node的邻接点."""
        neighbors: list[Scene] = [end for (start, end) in self.graph if start == node]

        return neighbors

    def __getitem__(self, edge: tuple[Scene, Scene]):
        return self.graph[edge]

def find_shortest_path(
        graph: Graph, 
        start: Scene, 
        target: Scene,
) -> Optional[list[Scene]]:
    """采用BFS,查找从start到target的无权最短路径"""
    parent: dict[Scene, Scene | None] = { start: None, }
    to_visit: deque[Scene] = deque()
    to_visit.append(start)

    found = False
    current: Scene | None = None
    while to_visit:
        current = to_visit.popleft()
        if current == target:
            found = True
            break

        for neighbor in graph.neighbors(current):
            if neighbor not in parent:
                parent[neighbor] = current
                to_visit.append(neighbor)

    if not found:
        return None

    shortest_path: list[Scene] = []
    while current is not None:
        shortest_path.append(current)
        current = parent[current]

    shortest_path.reverse()

    return shortest_path
