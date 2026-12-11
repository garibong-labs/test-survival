# Dashboard

Build one offline HTML page that shows several experiments.

## Building the dashboard

Create an `experiments.yaml` file with a list of experiment paths, titles, and layouts:

```yaml
experiments:
  - path: /absolute/path/to/target-fork/experiments/first-run
    title: First experiment
    layout: unified
```

Supported layouts are `unified`, `per-group`, and `testpilot-ss`. See [examples/experiments.yaml](../examples/experiments.yaml) for examples of historical layouts.

Build the dashboard:

```sh
survival dashboard build --experiments experiments.yaml --out dashboard
```

Open `dashboard/index.html` in a browser. It is a single offline file and works from `file://`.
