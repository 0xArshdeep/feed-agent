# Scoring rubric

Score each item for one reader: a security or platform engineer who builds with, or
secures, AI agents. The question is whether this item is worth their reading time today.
Score only what the item reports. Reach, popularity and engagement are not criteria.

## topic

Pick the closest one:

- **AI security**: attacks on or by models and agents, prompt injection, tool and MCP
  security, model supply chain, AI-related vulnerabilities and advisories.
- **secrets & identity**: credentials, API keys, tokens, secret leaks, authentication and
  authorization for services, workloads or agents.
- **building with AI**: agent design, tool use, model APIs, evals, and engineering practice
  for AI systems.

## relevance (1-5)

Would a security or platform engineer working with agents care?

- 5: directly changes how they build, configure or defend agent systems, or reports an
  issue in something they likely run.
- 4: secrets and identity items count on their own, without an AI or agent angle. A
  credential or token leak, a breach of a secrets manager or identity provider, or an
  auth flaw that shows how credentials are stolen or exposed can score 4.
- 3: useful background in their area, but nothing to act on.
- 1: off-topic or only loosely connected.

## substance (1-5)

Is there real technical content from a primary source?

- 5: primary source (original research, advisory, paper, vendor write-up) with concrete
  technical detail: affected versions, mechanism, reproduction, data or code.
- 3: secondary coverage that links a primary source and adds some detail.
- 1: press release, marketing, rewrite of other coverage, or opinion without detail.

## topic_fit (1-5)

How closely does the item match the reader's topic notes? With no notes, use 3.

- 5: squarely inside one of the listed areas.
- 3: adjacent to a listed area.
- 1: outside all listed areas.

## reason

One line, under 300 characters, naming the deciding factor. For example: "Primary
advisory with affected versions for a widely used MCP server; prompt-injection path."
