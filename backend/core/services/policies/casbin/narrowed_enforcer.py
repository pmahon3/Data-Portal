# backend/core/services/policies/casbin/narrowed_enforcer.py
"""
Casbin's enforcer, with model.conf's matcher run over the stored policies on the request's path only,
not over every stored policy of every user.

Each user's policies on each storage instance are filed by path, action and (patterns) the file ending
they need, beside Casbin's own store and never in it; any change to the store drops the filing. A check
hands Casbin's own enforce_ex the policies that could cover the request, and Casbin decides as before.
When model.conf's matcher or effect isn't of the shape that makes this safe, every check is Casbin's
over every stored policy. Design: docs/design/decision-log.md#ds-policy-index (narrowing option).

Verifies: AC-1, AC-5, AC-6, AC-11 (docs/requirements/access-control.md)
"""

from __future__ import annotations

import ast
import bisect
import re
import threading
from collections import defaultdict

import casbin
from casbin.core_enforcer import CoreEnforcer

# Characters wcmatch reads as a pattern (with GLOBSTAR | CASE); it also reads an empty part as one slash
PATTERN_CHARACTERS = set("*?[\\")
# The matcher's top-level parts, as Casbin holds them, that let a check use only the rows on its path
NARROWED_PARTS = ("r_sub == p_sub", "r_dom == p_dom", "covers(r_obj, p_obj)")
ACTION_PART = 'r_act == p_act or p_act == "*"'
NARROWED_EFFECT = "some(where (p_eft == allow))"
REQUEST_TOKENS = ["r_sub", "r_dom", "r_obj", "r_act"]
POLICY_TOKENS = ["p_sub", "p_dom", "p_obj", "p_act"]
# A folder request: every pattern counts, whatever file ending it needs
ANY_ENDING = object()
# Casbin's methods that change or reload the stored policies, besides the "_add_polic", "_remove_" and
# "_update_" ones
CHANGES = (
    "clear_policy",
    "load_policy",
    "load_filtered_policy",
    "load_increment_filtered_policy",
    "load_model",
    "add_function",
)


def filed_at(path: str) -> tuple[str, bool]:
    """
    Return the path a stored policy is filed at, and whether it's a pattern: a folder ends in "/", and a
    pattern is filed at its folders before the first part with a pattern character or an empty part.
    Everything ("**"), a folder at any depth ("folder/**") and what is directly in a folder ("folder/*")
    are filed at that folder, if it is written without a pattern character or an empty part: covers()
    decides which of the requests under it each reaches.

    Example: "**" -> ("", False); "b/f/**" -> ("b/f/", False); "b/f/*" -> ("b/f/", False)
    Example: "b/f/x.nii" -> ("b/f/x.nii", False); "b/sub-*/anat/*" -> ("b/", True); "b//*" -> ("b/", True)
    """
    if path == "**":
        return "", False
    folder = path.removesuffix("/**") if path.endswith("/**") else path.removesuffix("/*")
    if folder != path and not PATTERN_CHARACTERS & set(folder) and "" not in folder.split("/"):
        return folder + "/", False
    parts = path.split("/")
    is_pattern = False
    for part in parts:
        if PATTERN_CHARACTERS & set(part):
            is_pattern = True
    if not is_pattern:
        return path, False
    folders = ""
    for part in parts:
        if part == "" or PATTERN_CHARACTERS & set(part):
            break
        folders += part + "/"
    return folders, True


def ending_needed(pattern: str) -> str | None:
    """
    Return the file ending (the text after a name's last ".") every file a pattern matches has, or None if
    the pattern doesn't fix one: its last part's text after the last pattern character, if that has a ".".

    Example: "b/**/*.nii" -> "nii"; "b/*.nii.gz" -> "gz"; "b/sub-*/x.json" -> "json"
    Example: "b/*.[nN]ii" -> None; "b/f/x?" -> None
    """
    last = pattern.rsplit("/", 1)[-1]
    cut = max(last.rfind("*"), last.rfind("?"), last.rfind("]"), last.rfind("\\"))
    tail = last[cut + 1:]
    if "." not in tail:
        return None
    return tail.rsplit(".", 1)[1]


def ending_of(request: str) -> str | None:
    """
    Return the text after the last "." of a requested file's name, or None.

    Example: "b/f/x.nii.gz" -> "gz"; "b/f/README" -> None
    """
    name = request.rsplit("/", 1)[-1]
    if "." not in name:
        return None
    return name.rsplit(".", 1)[1]


def folders_of(path: str):
    """
    Yield "" and every folder a path is in, and the path itself if it's a folder.

    Example: "b/f/x.nii" -> "", "b/", "b/f/"; "b/f/" -> "", "b/", "b/f/"
    """
    yield ""
    slash = path.find("/")
    while slash != -1:
        yield path[: slash + 1]
        slash = path.find("/", slash + 1)


class UserPolicies:
    """One user's stored policies on one storage instance, filed by path, action and file ending."""

    def __init__(self, rows: list[list[str]]):
        # path -> rows; (path, action) -> rows that aren't patterns; (path, action) -> pattern rows;
        # (path, action, ending or None) -> pattern rows
        self.at = defaultdict(list)
        self.plain = defaultdict(list)
        self.patterns = defaultdict(list)
        self.patterns_by_ending = defaultdict(list)
        for row in rows:
            path, is_pattern = filed_at(row[2])
            self.at[path].append(row)
            if is_pattern:
                self.patterns[(path, row[3])].append(row)
                self.patterns_by_ending[(path, row[3], ending_needed(row[2]))].append(row)
            else:
                self.plain[(path, row[3])].append(row)
        # Sorted paths, all and by action, for the rows below a folder
        self.paths = sorted(self.at)
        self.paths_by_action = defaultdict(list)
        for path in self.paths:
            for action in sorted({row[3] for row in self.at[path]}):
                self.paths_by_action[action].append(path)
        # (folder, action, ending) -> rows filed at the folder and above it, kept for the folder's siblings
        self._above = {}

    def _filed(self, path: str, action: str | None, ending) -> list[list[str]]:
        """Return the rows filed at a path that could apply to the action (any, if None) and file ending."""
        if action is None:
            return list(self.at.get(path, ()))
        if action == "*":
            actions = ["*"]
        else:
            actions = [action, "*"]
        found = []
        for held in actions:
            found.extend(self.plain.get((path, held), ()))
            if ending is ANY_ENDING:
                found.extend(self.patterns.get((path, held), ()))
            else:
                found.extend(self.patterns_by_ending.get((path, held, None), ()))
                if ending is not None:
                    found.extend(self.patterns_by_ending.get((path, held, ending), ()))
        return found

    def _filed_above(self, folder: str, action: str | None, ending) -> list[list[str]]:
        """Return the rows filed at a folder and every folder above it, remembered for its siblings."""
        key = (folder, action, ending)
        found = self._above.get(key)
        if found is None:
            found = []
            for path in folders_of(folder):
                found.extend(self._filed(path, action, ending))
            if len(self._above) > 4096:
                self._above.clear()
            self._above[key] = found
        return found

    def candidates(self, request: str, action: str | None = None) -> list[list[str]]:
        """
        Return every stored row that could cover the request for the action (any action, if None): rows
        filed at the request and the folders above it, and for a folder every row filed below it.

        Example: with "b/**" and "b/f/*.nii" held, "b/f/x.txt" -> the "b/**" row only
        """
        if request.endswith("/"):
            found = list(self._filed_above(request, action, ANY_ENDING))
            if action is None:
                lists = [(self.paths, None)]
            else:
                lists = []
                for held in {action, "*"}:
                    lists.append((self.paths_by_action.get(held, []), held))
            for paths, held in lists:
                start = bisect.bisect_right(paths, request)
                end = bisect.bisect_left(paths, request + "\U0010ffff")
                for path in paths[start:end]:
                    for row in self.at[path]:
                        if held is None or row[3] == held:
                            found.append(row)
            return found
        if action is None:
            ending = ANY_ENDING
        else:
            ending = ending_of(request)
        slash = request.rfind("/")
        if slash == -1:
            above = self._filed("", action, ending)
        else:
            above = self._filed_above(request[: slash + 1], action, ending)
        own = self._filed(request, action, ending)
        if not own:
            return above
        return above + own


def _as_python(part: str) -> str:
    """
    Return a matcher part as Python writes it, so parts written with other spacing or quotes compare equal.

    Example: 'r_act == p_act or p_act == "*"' -> "r_act == p_act or p_act == '*'"
    """
    return ast.unparse(ast.parse(part, mode="eval").body)


def _matcher_parts(matcher: str) -> set[str] | None:
    """
    Return the parts of a matcher's top-level "and", as Python writes them, or None if its top level isn't
    an "and". Casbin reads "&&" as and, "||" as or, "!" as not.

    Example: 'r_sub == p_sub && (r_act == p_act || p_act == "*")' -> {"r_sub == p_sub", "r_act == p_act or p_act == '*'"}
    """
    text = re.sub(r"!(?!=)", " not ", matcher.replace("&&", " and ").replace("||", " or "))
    try:
        top = ast.parse(text, mode="eval").body
    except SyntaxError:
        return None
    if not (isinstance(top, ast.BoolOp) and isinstance(top.op, ast.And)):
        return None
    return {ast.unparse(part) for part in top.values}


class NarrowedEnforcer(casbin.Enforcer):
    """
    Casbin's Enforcer, deciding each check over the stored rows on the request's path (as Casbin's own
    FastEnforcer narrows by field values). Rows are filed when first needed after a change.
    """

    def __init__(self, *args, **kwargs):
        self._lock = threading.RLock()
        self._version = 0
        # (version, store list, store length, rows grouped by user and instance, filings built so far)
        self._filed = (-1, None, 0, {}, {})
        # (version, narrowable, narrowable by action)
        self._shape = (-1, False, False)
        self._expressions = {}
        super().__init__(*args, **kwargs)

    def _changed(self) -> None:
        """Note a change to the stored policies or the model: filings and the parsed matcher are dropped."""
        self._version += 1
        self._expressions = {}

    def narrowable(self) -> bool:
        """
        Return whether a check can use only the rows on its path: requests and policies are (sub, dom, obj,
        act), the matcher's top level is an "and" with NARROWED_PARTS among its parts, and the effect is
        NARROWED_EFFECT. Rows are narrowed by action too only if ACTION_PART is also a top-level part.
        """
        if self._shape[0] != self._version:
            narrowable = False
            by_action = False
            try:
                tokens_ok = (
                    self.model["r"]["r"].tokens == REQUEST_TOKENS
                    and self.model["p"]["p"].tokens[:4] == POLICY_TOKENS
                )
                parts = _matcher_parts(self.model["m"]["m"].value)
                effect = "".join(self.model["e"]["e"].value.split())
            except KeyError:
                tokens_ok = False
                parts = None
                effect = ""
            if tokens_ok and parts is not None and effect == "".join(NARROWED_EFFECT.split()):
                narrowable = True
                for part in NARROWED_PARTS:
                    if _as_python(part) not in parts:
                        narrowable = False
                by_action = narrowable and _as_python(ACTION_PART) in parts
            self._shape = (self._version, narrowable, by_action)
        return self._shape[1]

    def user_policies(self, sub: str, dom: str) -> UserPolicies:
        """Return one user's stored rows on one instance, filed: built after any change, then kept."""
        store = self.model["p"]["p"].policy
        version, filed_store, filed_length, grouped, built = self._filed
        # A change through Casbin moves the version; a store replaced or resized another way is noticed too
        if version != self._version or filed_store is not store or filed_length != len(store):
            grouped = defaultdict(list)
            for row in store:
                grouped[(row[0], row[1])].append(row)
            built = {}
            self._filed = (self._version, store, len(store), grouped, built)
        key = (sub, dom)
        if key not in built:
            built[key] = UserPolicies(grouped.get(key, []))
        return built[key]

    def _get_expression(self, expr, functions=None):
        """Return Casbin's parsed matcher: parsed once while checks are narrowed, on every call otherwise."""
        if not self.narrowable():
            return CoreEnforcer._get_expression(expr, functions)
        expression = self._expressions.get(expr)
        if expression is None:
            expression = CoreEnforcer._get_expression(expr, functions)
            self._expressions[expr] = expression
        return expression

    def enforce(self, *rvals) -> bool:
        """
        Decide a request (sub, dom, obj, act) with Casbin's own enforce_ex, over the stored rows that could
        cover it; over every stored row if the model doesn't allow narrowing.
        """
        if len(rvals) != 4 or not self.narrowable():
            return super().enforce(*rvals)
        sub, dom, obj, act = rvals
        if self._shape[2]:
            action = act
        else:
            action = None
        with self._lock:
            assertion = self.model["p"]["p"]
            store = assertion.policy
            assertion.policy = self.user_policies(sub, dom).candidates(obj, action)
            try:
                result, _ = self.enforce_ex(*rvals)
            finally:
                assertion.policy = store
        return result


def _noting_changes(method):
    """Wrap a Casbin method that changes the stored policies or the model so the change is noted."""

    def noting(self, *args, **kwargs):
        with self._lock:
            result = method(self, *args, **kwargs)
            self._changed()
            return result

    noting.__name__ = method.__name__
    noting.__doc__ = method.__doc__
    return noting


for _name in dir(casbin.Enforcer):
    if _name.startswith(("_add_polic", "_remove_", "_update_")) or _name in CHANGES:
        setattr(NarrowedEnforcer, _name, _noting_changes(getattr(casbin.Enforcer, _name)))
