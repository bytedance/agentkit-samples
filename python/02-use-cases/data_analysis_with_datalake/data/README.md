# IMDb LanceDB Dataset

The sample opens both tables directly from `bundled/`:

- `imdb_top_1000.lance/`: 1,000 movies and their poster embeddings.
- `metadata_table.lance/`: column descriptions and their embeddings.

Keep the full directory structure of each LanceDB table. To run a top-N analysis,
sort the rows and use `LIMIT` in the query rather than truncating the dataset.

## Rebuild

From the sample directory, after installing its dependencies and configuring
`MODEL_AGENT_API_KEY`:

```bash
python data/build_imdb_dataset.py
```

The script builds and verifies both tables under `data/lance_catalog/default/`.
To refresh the published snapshot, review the generated data and replace both
table directories in `bundled/` together. Do not merge directories from different
builds. The source CSV, embedding checkpoint and build manifest are not runtime
inputs and should stay out of the published snapshot.

Use `--force-download` to download the source CSV again, or
`--force-embeddings` to regenerate all poster embeddings.
