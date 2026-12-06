# QoS VNF

## 1. Container & CORE Setup

Build, start, and open the CORE GUI from the host:

```bash
bash docker/core.bash --build
bash docker/core.bash --start
bash docker/core.bash --gui
```

*(Run `bash docker/core.bash --help` for all container options.)*

In the CORE GUI, **start the session**.

## 2. Running Scenarios

Open a shell inside the container and navigate to the project directory:

```bash
bash docker/core.bash --shell
cd /workspace/qos-vnf
```

Start the background servers and passive monitor:

```bash
./tools/scenario.py --start
```

Run an experiment (`duration` in seconds):

```bash
# Baseline (no QoS)
./tools/scenario.py --baseline <duration>

# QoS enabled (DiffServ + Firewall + Classifier)
./tools/scenario.py --qos <duration>
```

Stop all servers, classifier, and monitor processes when finished:

```bash
./tools/scenario.py --stop
```

## 3. Results

Generated CSV and JSON metrics are saved in:

```bash
cd results/
```


## Missing

Grafana and better ways to see policer and classif working