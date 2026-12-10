"""English-to-AST compiler boundary owned by Rishad."""

from .contracts import CompiledRuleset, RawRuleset


async def compile_ruleset(raw: RawRuleset) -> CompiledRuleset:
    """Compile all enabled rules or raise the shared CompilationError."""
    raise NotImplementedError
