"""Nothing synchronous touches the database on the event loop in VTT's extensions (Zephyrex RPG,
2026-12-14: server-framework's QueryBudget, in raise mode, found VTT abilities' manager calls on
the loop's thread).

The framework runs a plain ``def`` custom route or backend selector on its threadpool and awaits
an ``async def`` one on the loop. Abilities are coroutines by convention (their callers await
them): one whose body only calls synchronous managers is a plain ``def`` under ``@off_loop``. So
a coroutine here is one that awaits real I/O (the cloud store, another ability), and every
synchronous manager call in it goes through ``call_off_loop``. Those are listed in REVIEWED; a
new one fails this test until it is reviewed and listed, and one that no longer awaits anything
fails it too, until it is made a plain ``def``.
"""

import ast
from pathlib import Path
from typing import Iterator

EXTENSIONS = Path(__file__).resolve().parent.parent

# file (from extensions/), function: coroutines that await real I/O, their sync calls off the loop.
REVIEWED = frozenset(
    {
        ("rpg_scene/EXT_RPGScene.py", "map_location"),  # awaits map_location_for
        ("rpg_scene/EXT_RPGScene.py", "set_stamps"),  # checks its stamps, then set_stamps_for via call_off_loop
        ("rpg_table/EXT_RPGTable.py", "roll_to_table"),  # awaits the dice abilities; seats and line via call_off_loop
        ("rpg_scene/BLL_RPGScene.py", "map_location_for"),  # awaits the cloud; three phases via call_off_loop
        ("rpg_scene/BLL_RPGScene.py", "_uploaded_map"),  # awaits the cloud's download
        ("rpg_scene/BLL_RPGScene.py", "_stored_map"),  # awaits the cloud's upload
        ("rpg_scene/BLL_RPGScene.py", "portrait_for"),  # awaits the cloud's download
        ("rpg_scene/BLL_RPGScene.py", "background_for"),  # awaits the cloud's download
        ("rpg_scene/BLL_RPGScene.py", "map_location_route"),  # awaits map_location_for
        ("rpg_scene/BLL_RPGScene.py", "portrait_route"),  # awaits portrait_for
        ("rpg_scene/BLL_RPGScene.py", "background_route"),  # awaits background_for
    }
)


def _coroutines() -> Iterator[tuple[str, str, bool, list[str]]]:
    for path in sorted(EXTENSIONS.glob("*/*.py")):
        if path.name.endswith("_test.py"):
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                awaits = any(isinstance(one, (ast.Await, ast.AsyncFor, ast.AsyncWith)) for one in ast.walk(node))
                decorators = [ast.unparse(one).split("(")[0] for one in node.decorator_list]
                yield str(path.relative_to(EXTENSIONS)), node.name, awaits, decorators


def test_no_coroutine_holds_the_loop_without_awaiting_anything() -> None:
    idle = [f"{where}:{name}" for where, name, awaits, _ in _coroutines() if not awaits]
    assert not idle, (
        "these coroutines await nothing, so their synchronous calls hold the event loop: an ability is a "
        "plain def under @off_loop, a custom route or selector a plain def\n" + "\n".join(idle)
    )


def test_every_coroutine_that_awaits_is_reviewed() -> None:
    found = {(where, name) for where, name, awaits, _ in _coroutines() if awaits}
    unreviewed = sorted(found - REVIEWED)
    assert not unreviewed, (
        "a new coroutine: run each synchronous manager call in it through call_off_loop, then list it in "
        "REVIEWED\n" + "\n".join(f"{where}:{name}" for where, name in unreviewed)
    )
    gone = sorted(REVIEWED - found)
    assert not gone, "listed in REVIEWED but no longer a coroutine that awaits: drop it\n" + "\n".join(map(str, gone))


def _on_loop_calls(node: ast.AST) -> Iterator[ast.Call]:
    """The calls a coroutine makes itself: not those inside a lambda or a nested def, which it hands
    to a worker thread."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(child, ast.Call):
            yield child
        yield from _on_loop_calls(child)


def test_no_coroutine_builds_a_manager_on_the_loop() -> None:
    """Building a manager reads its requester, so call_off_loop(Manager(...).get) still reads on the
    loop: build it inside the lambda, or the def, that call_off_loop runs."""
    built = []
    for path in sorted(EXTENSIONS.glob("*/*.py")):
        if path.name.endswith("_test.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            for call in _on_loop_calls(node):
                name = ast.unparse(call.func).split(".")[-1]
                if name.endswith("Manager") or name in {"_trusted", "trusted", "as_requester", "scenes"}:
                    built.append(f"{path.relative_to(EXTENSIONS)}:{call.lineno} {node.name} builds {ast.unparse(call.func)}")
    assert not built, "managers built on the event loop\n" + "\n".join(built)


def test_off_loop_abilities_stay_coroutines_with_their_signature() -> None:
    import inspect

    from zephyrex.extensions.rpg_combat.EXT_RPGCombat import RPGCombatExtension

    ability = RPGCombatExtension.cast_spell
    assert inspect.iscoroutinefunction(ability)
    assert list(inspect.signature(ability).parameters)[:3] == ["requester_id", "person_id", "spell"]
