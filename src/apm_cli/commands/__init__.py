"""Commands package for APM CLI.

Every verb module loads on dispatch (see ``apm_cli.cli._LazyCommand``); this
package imports none of them, so importing one verb does not import another.
"""
