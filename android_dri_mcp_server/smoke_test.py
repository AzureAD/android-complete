# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Opt-in, read-only smoke test. Requires Azure identity and resource access."""

import asyncio
import json

from android_dri_mcp_server.search_tools import batch_search, search_tsgs


async def main():
    """Exercise both search interfaces without modifying any incident."""
    tsgs = json.loads(await search_tsgs("broker silent token acquisition failure", max_results=3))
    if "error" in tsgs:
        raise RuntimeError(tsgs["error"])
    print(f"TSG results: {len(tsgs['tsg_results'])}")
    batch = json.loads(await batch_search(
        '[{"type":"tsg","query":"PRT acquisition failure"}]', max_results_per_search=3,
    ))
    if "error" in batch:
        raise RuntimeError(batch["error"])
    print(f"Batch searches completed: {len(batch['searches'])}")


if __name__ == "__main__":
    asyncio.run(main())
