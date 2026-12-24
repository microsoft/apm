"""APM compilation module for generating AGENTS.md files."""

from apm_cli._lazy_exports import lazy_exports

# Loaded on first use, so importing one submodule (install imports
# link_resolver) does not load the compiler.
_EXPORTS = {
    "AgentsCompiler": "agents_compiler",
    "CompilationConfig": "agents_compiler",
    "CompilationResult": "agents_compiler",
    "TemplateData": "template_builder",
    "UserRootCompileResult": "user_root_context",
    "build_conditional_sections": "template_builder",
    "compile_agents_md": "agents_compiler",
    "compile_user_root_contexts": "user_root_context",
    "find_chatmode_by_name": "template_builder",
    "render_instructions_block": "template_builder",
    "resolve_markdown_links": "link_resolver",
    "validate_link_targets": "link_resolver",
}

__getattr__ = lazy_exports(__name__, _EXPORTS)

__all__ = [  # noqa: RUF022
    # Main compilation interface
    "AgentsCompiler",
    "compile_agents_md",
    "CompilationConfig",
    "CompilationResult",
    # User-scope root context compilation
    "compile_user_root_contexts",
    "UserRootCompileResult",
    # Template building
    "build_conditional_sections",
    "render_instructions_block",
    "TemplateData",
    "find_chatmode_by_name",
    # Link resolution
    "resolve_markdown_links",
    "validate_link_targets",
]
