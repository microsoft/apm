# APM adopters

Organizations and projects using Agent Package Manager (APM).
Inclusion records usage, not endorsement. Entries describe only the scope
the adopter has agreed to make public.

See the [CNCF definition of an adopter](https://github.com/cncf/toc/blob/main/FAQ.md#what-is-the-definition-of-an-adopter).

## Adopters

| Organization | Type | Adoption Level | Description |
| ------------ | ---- | -------------- | ----------- |
| ENCAMINA | Consultancy, End-User Organization, Project | Production | Uses APM to govern skills, instructions, agents, and MCP distributions and configurations across initiatives managed in both Azure DevOps and GitHub. |
| EPAM | Consultancy, Contributor, End-User Organization | Production | Uses, actively contributes to, and consults on APM. |
| GitHub | CNCF End-User Member, Project | Production | [GitHub Agentic Workflows](https://github.github.com/gh-aw/reference/dependencies/) uses APM to integrate shared packages. GitHub uses APM internally to distribute skills and plugins. |
| Grupo Universal | End-User Organization | Production | Uses APM to package and distribute agent skills, prompts and MCP configurations across internal agent DevOps projects. |
| iFood | End-User Organization | Production | Uses APM to keep agent repositories harness-agnostic across multiple business units and teams, with tiered primitive distribution and composable CI policy enforcement from org to team level. |
| Lloyds Banking Group | End-User Organization | Production | Uses APM as dev tool for AI Skills distribution. |
| oh-my-agent | Project | Production | Publishes the oh-my-agent multi-agent harness as an APM package from a single plugin.json source of truth; users install its skills, agents, workflows, and rules via apm. |
| PRODYNA SE | Consultancy, Contributor, End-User Organization | Production | Uses, contributes to, and consults on APM. |
| Simafri | End-User Organization | Dev/Test | Web hosting provider. Uses APM to share the same writing and delivery instructions for coding agents across its repositories. |
| Sopra Steria | End-User Organization | Production | Uses APM. |
| Supermodular | Consultancy, Contributor, End-User Organization | Production | Uses APM internally and at customers to package and distribute agent skills and agents. Contributed `apm auth` for git host credentials. |
| WTW | End-User Organization | Production | Uses APM. |

Type and adoption level are optional. Blank fields mean that the information
is not publicly specified, not that usage is absent.

## Add or update an entry

No issue or scope approval is needed. Two ways, pick the easier one:

- **Fill in the [adopter form](https://github.com/microsoft/apm/issues/new?template=adopter.yml).**
  A maintainer opens the PR and asks you to confirm the wording.
- **Open a one-row pull request** yourself. You can skip the PR template
  sections; a one-line description is enough.

Each row describes one organization or project, sorted alphabetically by the
Organization column:

- **Organization:** the name approved for public listing. An approved industry
  description may be used instead when the organization needs to remain anonymous.
- **Type (optional):** CNCF End-User Member, End-User Organization, Service
  Provider, Project, or Consultancy. Choose based on how APM is used; more than
  one type may apply. APM also accepts Contributor, a project-specific type that
  is not a CNCF category, for organizations that contribute to APM.
- **Adoption Level (optional):** Production, Dev/Test, Trialing, or Evaluating.
  Leave blank if the stage is not confirmed or cannot be disclosed.
- **Description:** a short, factual statement approved for publication.
  "Uses APM." is sufficient when further details cannot be shared.

Confirm that the organization permits the proposed public name and wording.
Do not include private correspondence, contact details, internal system names,
customer identities, or deployment details without permission.

List direct adopters, not a service provider's customers solely because they
indirectly benefit from APM. Keep entries accurate as usage changes.
