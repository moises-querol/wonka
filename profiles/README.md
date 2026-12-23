# Profiles

Each `*.toml` file in this folder, beside the config file, holds profiles:
a model and its tuning, one table each. The config file's `[roles]` table
names the profile each role runs, so plan and review can run a strong model
and the small roles a cheap one.

`example.toml` holds only comments, so it adds no profile. Copy it to
another name and remove the comment marks to start. `docs/guide/configuration.md`,
under "Profiles" and "Roles", lists every setting.
