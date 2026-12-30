from graph.models import CallGraph


def components(graph: CallGraph) -> dict[str, str]:
    reverse = {name: [] for name in graph.bodies}
    finished = []
    seen = set()
    for root in graph.bodies:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(graph.bodies[root]["calls"]))]
        while stack:
            caller, edges = stack[-1]
            for site in edges:
                target = site["target"]
                if target not in reverse:
                    continue
                reverse[target].append(caller)
                if target not in seen:
                    seen.add(target)
                    stack.append((target, iter(graph.bodies[target]["calls"])))
                    break
            else:
                finished.append(caller)
                stack.pop()

    groups = {}
    for root in reversed(finished):
        if root in groups:
            continue
        groups[root] = root
        pending = [root]
        while pending:
            for caller in reverse[pending.pop()]:
                if caller not in groups:
                    groups[caller] = root
                    pending.append(caller)
    return groups
