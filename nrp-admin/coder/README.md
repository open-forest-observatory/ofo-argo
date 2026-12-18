# Coder on NRP (namespace `ucdavis-focal`)

Self-hosted [Coder](https://coder.com) (browser-based / remote dev workspaces) running in our NRP (Nautilus)
namespace, at **https://focal-coder.nrp-nautilus.io**. Workspaces are pods in the same namespace, so they can
use the namespace's PVCs and secrets.

Based on NRP's guide ([nrp.ai/documentation/userdocs/coder/deploy](https://nrp.ai/documentation/userdocs/coder/deploy/))
and Coder's Kubernetes install docs ([coder.com/docs/install/kubernetes](https://coder.com/docs/install/kubernetes)).
NRP also runs a shared instance at coder.nrp-nautilus.io; we self-host to control templates and use our own namespace.

## Contents

| Path | Purpose |
| --- | --- |
| `postgres/coder-db.yaml` | CloudNativePG Postgres cluster (`coder-db`). The operator generates secret `coder-db-app` |
| `helm/values.yaml` | Coder Helm chart values (DB URL, access URL, HAProxy ingress, resources) |
| `shared/ofo-share.yaml` | 4 TiB CephFS volume shared read-write by all workspaces, at `/ofo-share` |
| `templates/focal/main.tf` | Workspace template (Kubernetes Deployment + RBD home PVC), adapted for NRP policies |
| `templates/focal/modules/selkies/` | Vendored copy of Selkies' Coder module, changed to open the app in a browser tab. `UPSTREAM.md` gives the upstream commit and how to update |
| `images/workspace/` | The OFO workspace image (Ubuntu 26.04, Selkies KDE desktop): `Dockerfile.selkies`, with the tools installed by `install-tools.sh` |
| `../../.github/workflows/publish-coder-workspace-image.yml` | Builds it to `ghcr.io/open-forest-observatory/coder-workspace-selkies` |

## Design decisions

- **Postgres:** CloudNativePG, 2 instances (primary + replica on different nodes, automatic failover;
  a single instance was lost to an NRP node going NotReady during the first install), 10Gi `rook-ceph-block` each.
  The database and the Coder server both prefer US West nodes, where the storage is. Coder reads the connection URI straight from the
  operator-generated secret, so no password is handled by hand or stored in this repo.
- **Ingress / TLS:** HAProxy (`ingressClassName: haproxy`) on a `*.nrp-nautilus.io` host, using NRP's
  wildcard certificate. `secretName: ssl-key` deliberately names a secret that does not exist, so HAProxy falls back
  to the platform certificate.
- **No wildcard access URL:** `*.focal-coder.nrp-nautilus.io` is not covered by NRP's certificate, and a wildcard
  Ingress needs a Gatekeeper exception. Workspace apps such as code-server are served from a path on the main URL instead.
- **Auth:** Coder's built-in username/password login for now. See [Adding GitHub login later](#adding-github-login-later).
- **GPU toggle:** the workspace template can attach one `nvidia.com/gpu`. NRP's policy says Deployments can't
  request GPUs, and workspaces are Deployments. NRP support (granting the lifetime exception, Dec 2026) indicated GPU
  workspaces were fine, though they may have assumed workspaces aren't Deployments. Tested 2026-12-04: the GPU workspace scheduled and `nvidia-smi` works.
  If NRP objects later,
  switch GPU workspaces to bare pods (`kubernetes_pod_v1`), which need an exception to NRP's 6-hour pod limit.
- **NRP usage attribution:** NRP's webhook stamps `nrp.ai/username` on objects with the creator's identity. All
  workspace Deployments and pods are created by Coder, so they're stamped `system:serviceaccount:ucdavis-focal:coder`,
  not the Coder user who owns them. NRP's "max 4 policy-violating pods per user" rule therefore effectively applies
  to the whole team's workspaces together. Keep idle workspaces small, with the GPU off, or stopped.
- **NRP resource policy:** limits must be within 20% of requests, so every pod here sets requests equal to limits.
  Pods at or below 1 CPU / 2 GB are exempt from the usage-ratio rules, so the server and DB are sized to fit.
  Workspace Deployments are deleted when a workspace stops (the home PVC is kept), and autostop keeps idle ones from
  holding resources.

## Prerequisites

- The namespace `ucdavis-focal` exists (created in the NRP portal) and you are a namespace admin.
- Local tools: `kubectl`, `helm` (v3).
- An NRP kubeconfig. All commands below assume:

```bash
export KUBECONFIG=~/.nrp/nrp.kubeconfig
export NS=ucdavis-focal
cd ~/repos/ofo-argo/nrp-admin/coder
```

## Setup

### 1. Check permissions and the operator

The Helm chart creates a Role and RoleBinding, and the template creates Deployments and PVCs. Each of these should print `yes`:

```bash
for r in roles rolebindings serviceaccounts deployments persistentvolumeclaims ingresses; do
  echo -n "$r: "; kubectl auth can-i create $r -n $NS
done
```

The CloudNativePG CRD must be present on the cluster:

```bash
kubectl api-resources --api-group=postgresql.cnpg.io
```

### 2. Request the long-running-service exception from NRP

*Status: granted for `ucdavis-focal` by NRP support on 2026-12-04.*

NRP deletes Deployments after 2 weeks (after 3 warning notices) unless the namespace is on the exception list.
Ask NRP support (contact options at [nrp.ai](https://nrp.ai/documentation/)) to add `ucdavis-focal`.
Give the purpose (a Coder server plus on-demand dev workspaces for the OFO/FOCAL team), an estimated service
period, and the URL. This can happen in parallel with the next steps. NRP's guide also asks self-hosters to give
NRP admins Coder admin accounts; their emails are listed on the
[deploy page](https://nrp.ai/documentation/userdocs/coder/deploy/).

### 3. Create the Postgres database

```bash
kubectl apply -f postgres/coder-db.yaml
kubectl get cluster -n $NS coder-db -w     # wait for STATUS "Cluster in healthy state"
kubectl get secret -n $NS coder-db-app     # generated by the operator; holds key `uri`
```

### 4. Install Coder with Helm

Pinned to the stable release current when this was written (2.38.6). To pick a newer one, see
`helm search repo coder-v2/coder --versions` and Coder's release notes.

```bash
helm repo add coder-v2 https://helm.coder.com/v2
helm repo update
helm install coder coder-v2/coder -n $NS -f helm/values.yaml --version 2.38.6
```

Then verify:

```bash
kubectl get pods,svc,ingress -n $NS -l app.kubernetes.io/name=coder
kubectl logs -n $NS deploy/coder --tail=50
curl -sv https://focal-coder.nrp-nautilus.io/healthz 2>&1 | grep -E "subject:|issuer:|^< HTTP"
```

Expect a Let's Encrypt certificate with subject `CN=nrp-nautilus.io` (it also covers `*.nrp-nautilus.io`) and
`HTTP/2 200`. A `503` just means the pod isn't Ready yet, so retry after a minute.

### 5. Create the first admin and install the CLI

1. Open https://focal-coder.nrp-nautilus.io. The first account created becomes the owner/admin. Store its
   credentials in the team password manager.
2. Install the CLI that matches the server version, then log in:

```bash
curl -fsSL https://focal-coder.nrp-nautilus.io/install.sh | sh
```

```bash
coder login https://focal-coder.nrp-nautilus.io
```

### 6. Push the workspace template

Create the shared volume first; every workspace mounts it and stays Pending without it (see
[Shared storage](#shared-storage)):

```bash
kubectl apply -f shared/ofo-share.yaml
kubectl get pvc ofo-share -n $NS   # expect STATUS Bound
```

```bash
coder templates push focal -d templates/focal --variable namespace=$NS --yes
```

Stop idle workspaces automatically. This makes NRP's idle-resource rules much harder to break:

```bash
coder templates edit focal --default-ttl 30h --activity-bump 3h
```

The template was first pushed as `kubernetes-nrp` and renamed in place, which keeps existing workspaces attached:
`coder templates edit kubernetes-nrp --name focal`.

### 7. Test

Create a workspace from the template in the UI (Templates → FOCAL → Create workspace), then:

```bash
kubectl get deploy,pvc,pods -n $NS -l app.kubernetes.io/part-of=coder
```

Open code-server from the workspace page, and test SSH with `coder config-ssh` then `ssh coder.<workspace>`.
Stop the workspace and re-run the `kubectl get` above. The `coder-<workspace-id>` Deployment and pod should be gone,
while `coder-<workspace-id>-home` PVC remains `Bound`. The `coder` Deployment and pod listed there are the Coder server,
which shares the label.

To confirm a workspace's resource limits from inside it, run
`cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/cpuset.cpus.effective; nproc`. Memory should equal the chosen GB in bytes.
CPU is enforced as dedicated cores (a cpuset, e.g. `4-5` and `nproc` = 2) because pods have Guaranteed QoS with whole
CPUs. So `cpu.max` reading `max` is expected. `htop` and `free` show the whole node, not the workspace's share.

### 8. Add users

Admin → Users → Create user (password login). Users can then run `coder login` and create workspaces.

### 9. OFO workspace image (the template's default image)

The template's **Image** parameter defaults to the OFO image (`Dockerfile.selkies`, image
`coder-workspace-selkies`), built from `images/workspace/`; the stock Coder image is the other option. It's built on Selkies' KDE Plasma image
(`selkies-egl-desktop`). The desktop is streamed to the browser as video, and it uses the GPU when one is attached
(CPU/x264 encoding otherwise). The template's `selkies` module (vendored in `templates/focal/modules/selkies/`, see its `UPSTREAM.md`) starts it and adds the **Selkies** app, opening in a browser tab. In this image
`sudo` is a fakeroot alias and `sudo-root` is real root; R's package installs are routed to `sudo-root`. The user is
`ubuntu` (UID 1000), with home `/home/ubuntu`; the stock Coder image's user is `coder`, with home `/home/coder`.

Why only Selkies: a VNC image (TigerVNC + noVNC) was tried with Xfce and then GNOME Flashback and dropped
(2026-12-06) in favor of one desktop. Modern GNOME Shell doesn't fit: on Ubuntu 26.04 it needs Wayland and
systemd, and without a GPU it renders in software and is sluggish. A GNOME-on-Selkies image for GPU workspaces
on a 24.04 base is a possible later experiment. The last VNC version is in git history (commit ad1059b, `images/workspace/Dockerfile.vnc`).

`install-tools.sh` installs the tools, one image layer per step (faster parallel pulls; see the script header).
Layers are zstd-compressed by the workflow. `glycin-rlimit-shim.c` works around GTK apps crashing on nodes that
report `MemAvailable: 0` (see the file).

The image installs:

- **JupyterLab**;
- Python 3.12 with packages from `requirements.txt` and the Metashape module, in the image env `/opt/envs/ofo`
  (see "Python in workspaces" below);
- R with r2u, so `install.packages()` installs Ubuntu binaries, with the packages in `r-packages.txt` preinstalled;
- QGIS desktop with the GRASS plugin. QGIS embeds Ubuntu's Python (3.14) and fails ("Couldn't load SIP module")
  if started from a shell with an env active, so `deact` first (or use the desktop menu). Standalone PyQGIS
  scripts must use `/usr/bin/python3`;
- Metashape Pro, both the GUI (`metashape`, also in the desktop menu) and the Python module;
- rclone and exiftool.

Tool choices follow the Jetstream2 dev VMs
([ofo-ansible](https://github.com/open-forest-observatory/ofo-ansible)), minus conda, RStudio Server, iRODS and Sublime.

All the apps are path-based, so they need no wildcard URL. Selkies doesn't document support for being served
under a path. If its app loads but never connects, that's the likely reason, and it would need the wildcard access URL.

1. Push changes under `images/workspace/` to GitHub. The workflow builds and pushes `:latest` (on main), a
   `:<branch>` tag and a `:sha-<commit>` tag. You can also run it by hand from the Actions tab (workflow_dispatch).
2. After the first build, make the package public (GitHub → open-forest-observatory → Packages →
   `coder-workspace-selkies` → Package settings → Change visibility). NRP pulls them anonymously.
3. Metashape license: workspaces read `AGISOFT_FLS` from the `agisoft-license` secret, the same one the Argo
   workflows use. Create it in this namespace:

```bash
kubectl create secret generic agisoft-license -n $NS --from-literal=license_server=<host:port>
```

   The value is `host:port` (port 5842). The Python module reads `AGISOFT_FLS`, and the startup script writes the
   GUI's `/opt/metashape-pro/server.lic` from it. The license server must be reachable from NRP. Metashape 2.x needs
   Agisoft's newer license server, not RLM.
4. Re-push the template (step 6). New workspaces get the OFO image by default; switch an existing one in its
   Settings → Parameters. The home directory is kept. The **OFO image tag** parameter defaults to `latest`, which
   exists only after a build on main. To test a branch's image, enter its branch tag (e.g. `dy-nrp-coder`) or a
   `sha-<commit>` tag.

To change versions, edit `METASHAPE_VERSION` in `Dockerfile.selkies` (keep it in line with the automate-metashape image
and the license), the Python version in `install-tools.sh`, or `requirements.txt` / `r-packages.txt`. To pin the
Selkies base, set `SELKIES_IMAGE` in `Dockerfile.selkies` to a dated tag (`26.04-YYYYMMDDHHMMSS`).

#### Python in workspaces

Like conda, but on uv: shells start stock (Ubuntu's Python 3.14, where `pip install` is refused, PEP 668), and you
activate a named env when you want one. The helpers come from `images/workspace/ofo-envs.sh` (installed as
`/etc/profile.d/ofo-envs.sh`, sourced by every interactive bash):

| Command | Does |
|---|---|
| `act` | List envs: yours (`~/envs`), then the image's (`/opt/envs`), and the active one |
| `act <name>` | Activate `~/envs/<name>`, else `/opt/envs/<name>` (tab-completes) |
| `deact` | Deactivate |
| `mkenv <name> [version]` | Create `~/envs/<name>` with Python `version` (default 3.12), including pip |

- **Image env `ofo`** (`/opt/envs/ofo`): Python 3.12, `requirements.txt` (incl. JupyterLab), and the Metashape
  module. JupyterLab runs from it and it's the default notebook kernel. Packages you add to it last only until the
  workspace restarts; to change it for everyone, edit `requirements.txt` and rebuild.
- **Your envs** (`~/envs/<name>`): on the home disk, so they persist. Their Python is downloaded by uv into
  `~/.local/share/uv/python` (also home disk), never Ubuntu's or the image's, so image rebuilds can't break them.
  Inside an activated env, install with `uv pip install <pkg>` (fast) or `pip install`. Metashape module:
  `uv pip install https://download.agisoft.com/Metashape-2.2.3-cp37.cp38.cp39.cp310.cp311-abi3-linux_x86_64.whl`.
- **Use an env in Jupyter:** `act <name>; uv pip install ipykernel; python -m ipykernel install --user --name <name>`.
  The kernel registration lives in `~/.local/share/jupyter`, so it persists.
- **Projects:** uv's own project workflow (`uv init`, `uv add <pkg>`, `uv run ...`, with a `.venv` in the project and
  a `uv.lock`) works as usual and doesn't need `act`.
- uv's download cache is `~/.cache/uv` (home disk); envs share files from it, so extra envs are cheap.

## Operations

**Upgrade Coder:** read the release notes first, then

```bash
helm repo update
helm upgrade coder coder-v2/coder -n $NS -f helm/values.yaml --version <new-version>
```

Update the pinned version in step 4 when you do.

**Update the template:** edit `templates/focal/main.tf`, then re-run the push command from step 6.
Running workspaces pick up the new version when they are next started or updated.

**Back up the DB (ad hoc):**

```bash
kubectl exec -n $NS coder-db-1 -c postgres -- pg_dump -d coder > coder-backup-$(date +%F).sql
```

Don't commit dumps.

**Teardown:** removes everything, including all workspace home volumes and the database:

```bash
helm uninstall coder -n $NS
```

```bash
kubectl delete -f postgres/coder-db.yaml
```

```bash
kubectl delete deploy,pvc -n $NS -l app.kubernetes.io/part-of=coder
```

The shared volume isn't labeled `part-of=coder`, so the line above leaves it. Deleting it destroys the team's
shared files, so copy out anything needed first:

```bash
kubectl delete -f shared/ofo-share.yaml
```

## Shared storage

`shared/ofo-share.yaml` is a single 4 TiB CephFS volume (`ReadWriteMany`, storage class `rook-cephfs`, the same
Ceph cluster as the home disks). The template mounts it read-write at `/ofo-share` in every workspace, from any
node, at the same time. Home folders differ: each is a separate Ceph block volume (`rook-ceph-block`, xfs), a
network-backed virtual disk that only its own workspace can attach.

- **Lifecycle:** it's created once with `kubectl apply` (setup step 6), not by the template, so deleting a workspace
  or the template never touches it.
- **Permissions:** every workspace runs as UID/GID 1000, so everyone can read and write everyone's files. CephFS
  ignores the pod's `fsGroup`, so a new volume's top folder is `root:root 755` (read-only to workspaces). The OFO
  image's start command fixes that with a non-recursive `sudo-root chown ubuntu:ubuntu /ofo-share`. A workspace
  on the stock Coder image doesn't, but once any OFO workspace has started, the share is writable for all.
- **Not backed up** by NRP. Keep originals of important data elsewhere (rclone is installed).
- **Good for** shared data, scripts and outputs. **Not for** files that several workspaces write at the same moment
  (SQLite databases, a Python env in use from two workspaces); file locking over CephFS is unreliable for that.
- **Speed:** a network filesystem: fine for large files, slower than the home disk for many small ones.
- **Grow it:** raise `storage` in the file and `kubectl apply -f shared/ofo-share.yaml` (CephFS expands online;
  it can't shrink).

## Excluded nodes

Some NRP nodes are broken in ways that affect us. Kubernetes has no namespace-wide way for us to avoid a
node (NRP's Gatekeeper mutations are cluster-scoped and admin-only, there's no Kyverno, and we can't edit the
namespace), so each workload carries a required `kubernetes.io/hostname NotIn [...]` node-affinity rule. The
list lives in three places; keep them identical:

- `templates/focal/main.tf`, `local.excluded_nodes` (workspaces)
- `helm/values.yaml`, `coder.affinity` (Coder server)
- `postgres/coder-db.yaml`, `spec.affinity.nodeAffinity` (database)

| Node | Added | Why |
|---|---|---|
| `ucm-fiona01.ucmerced.edu` | 2026-12-06 | Pods see `MemAvailable: 0 kB` in `/proc/meminfo`, which breaks GTK image loading (glycin; see `images/workspace/glycin-rlimit-shim.c`), and image pulls there were the slowest seen (3.5 to 6+ min). Reported to NRP. |

To change the list, edit all three files, then apply each:

```bash
coder templates push focal -d templates/focal --variable namespace=$NS --yes
```

```bash
helm upgrade coder coder-v2/coder -n $NS -f helm/values.yaml --version 2.38.6
```

```bash
kubectl apply -f postgres/coder-db.yaml
```

Workspaces pick up the template change on their next start. Already-running pods are never moved (the rule
is only checked at scheduling). The Helm upgrade restarts the Coder server (a minute of downtime), and CNPG
rolls the database instances one at a time, with a brief switchover if the primary restarts. Remove a node
from the list once NRP has fixed it.

## Adding GitHub login later

1. Create a GitHub OAuth app (org settings → Developer settings). Homepage: `https://focal-coder.nrp-nautilus.io`.
   Callback: `https://focal-coder.nrp-nautilus.io/api/v2/users/oauth2/github/callback`.
2. Store the credentials:

```bash
kubectl create secret generic coder-github-oauth -n $NS \
  --from-literal=client-id=<id> --from-literal=client-secret=<secret>
```

3. Add env vars to `helm/values.yaml`: `CODER_OAUTH2_GITHUB_CLIENT_ID` and `CODER_OAUTH2_GITHUB_CLIENT_SECRET`
   (from the secret via `secretKeyRef`), `CODER_OAUTH2_GITHUB_ALLOWED_ORGS=open-forest-observatory`, and
   `CODER_OAUTH2_GITHUB_ALLOW_SIGNUPS=true`. Then `helm upgrade` as above.
4. Existing password accounts may need to be switched over or recreated; check Coder's docs for the version in use.

## Troubleshooting

- **Coder pod stays `0/1` with `/healthz` timing out and ~0 CPU use:** it can't reach Postgres. Run
  `kubectl get pods -n $NS -o wide` and `kubectl get events -n $NS | grep NodeNotReady`. If the DB primary's node is
  down, CNPG should promote the replica; then `kubectl rollout restart -n $NS deploy/coder`.
- **Postgres cluster stuck or never healthy:** `kubectl describe cluster -n $NS coder-db` and `kubectl get events -n $NS`.
  If the operator can't reach the instance pod, NRP's namespace isolation may be blocking it. Ask NRP support.
- **Workspace pod Pending:** `kubectl describe pod -n $NS <pod>`. Usually the requested CPU or memory is unavailable
  or over quota. Choose a smaller size.
- **Agent never connects:** check the workspace pod logs. The pod must be able to reach the access URL to download
  the agent binary.
- **Deployments got a deletion notice from NRP:** the step 2 exception isn't in place yet.
