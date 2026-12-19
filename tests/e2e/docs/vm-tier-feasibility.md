# VM-Tier Feasibility Spike: QEMU/KVM headless for viswall e2e enforcement

Read-only spike, 2026-12-19. Question: can a per-run QEMU/KVM VM tier run headless
on (a) the Jenkins build node and (b) the Linux workstation?

> **Corrected verdict (2026-12-19, same day):** the original Jenkins NO-GO
> rested on a wrong premise — that the `build` agent executes inside the
> `jenkins` container. Read-only `ps aux` on the host disproves it (evidence
> below): the agent is a host JNLP process running as `sysop`, so Jenkinsfile
> `sh` steps run on the host and get the host's `/dev/kvm`. The Jenkins verdict
> is therefore CONDITIONAL GO; the systemd-in-Docker fallback below is kept
> only as historical context.

Verdicts:

| Target | Verdict | One-line reason |
|--------|---------|-----------------|
| Jenkins build node (10.80.2.251, `enterprise`) | **CONDITIONAL GO** | `sh` steps run on the host (JNLP agent as `sysop`, `ps aux` evidence below) where `/dev/kvm`, kvm/libvirt groups and QEMU 8.2.2 are available. Constraint is resources, not config: ~10 GiB free RAM, full swap, 32 GiB disk → one small VM, no parallel VMs. |
| Workstation (`wopr`, this box) | **GO** | kvm_amd loaded, `/dev/kvm` present, QEMU 8.2.2 + libvirt 10.0.0 + virt-install installed, `svm` CPU flag, 234G disk free, ~75G RAM available. |

Historical fallback, kept for the record only: the **systemd-in-Docker spike**
was proposed while the build agent was (wrongly) believed to run inside the
`jenkins` container. Likewise historical: recreating that container with
`--device /dev/kvm --group-add <kvm-gid>` — unnecessary, since build steps
never execute inside it.

---

## (a) Jenkins build node — CONDITIONAL GO

The `build` agent (per `ci/jenkins/Jenkinsfile`, "enterprise host, docker-backed
test sidecars") runs on 10.80.2.251. SSH from the workstation works with existing
key auth as `sysop` (also as `root`); `jenkins@` is denied. Jenkins itself is the
`jenkins/jenkins:lts` Docker container on this host (`slaveAgentPort=50000`) —
but that container is only the controller.

### Where build steps actually run — the agent is a host process (verified)

Read-only `ps aux` on the host (2026-12-19):

```
$ ssh sysop@10.80.2.251 'ps aux | grep [a]gent.jar'
sysop   ... java -jar /naspool/CI/agent-workspace/agent.jar
          -url http://10.80.2.251:8081/ ... -name build
          -workDir /naspool/CI/agent-workspace
```

The `build` agent is a JNLP `agent.jar` process running **as `sysop` on the
host**, workdir `/naspool/CI/agent-workspace` — not inside the jenkins
container. Every Jenkinsfile `sh` step therefore executes directly on the
host, with the host's devices, groups and tools.

### Host capability — GO at host level

```
$ ssh sysop@10.80.2.251 'uname -a; ls -l /dev/kvm; command -v virsh && virsh version; ...'
Linux enterprise 6.8.0-149-generic #149-Ubuntu SMP PREEMPT_DYNAMIC Fri Oct 23 13:21:10 UTC 2026 x86_64 GNU/Linux
crw-rw----+ 1 root kvm 10, 232 Nov 26 22:23 /dev/kvm
/usr/bin/virsh
Compiled against library: libvirt 10.0.0
Using API: QEMU 10.0.0
Running hypervisor: QEMU 8.2.2
flags: ... vmx ... ept vpid ...
vmx flags: vnmi preemption_timer posted_intr invvpid ept_x_only ept_ad ept_1gb ... unrestricted_guest ...
Filesystem                 Size  Used Avail Use% Mounted on
/dev/mapper/vgubuntu-root  114G   76G   32G  71% /
Mem:           62Gi        52Gi       9,9Gi        93Mi       1,4Gi        10Gi
Swap:          979Mi       979Mi       776Ki
kvm_intel             487424  0
kvm                  1404928  1 kvm_intel
/usr/bin/qemu-system-x86_64
/usr/bin/virt-install
uid=1000(sysop) ... groups=...,0(root),...,27(sudo),...,109(kvm),...,139(libvirt),141(docker)
```

- Intel CPU with `vmx` (hardware virtualization), `kvm_intel` loaded and idle.
- QEMU 8.2.2 / libvirt 10.0.0 / virt-install all present; `virsh -c qemu:///system
  list --all` works unprivileged as `sysop` (shows one shutoff VM `freedos1.3`).
- `/dev/kvm` exists with ACL `+` (sysop's `kvm` group membership covers it).

### The jenkins container — irrelevant to build steps (historical record of the wrong premise)

```
$ ssh sysop@10.80.2.251 'docker inspect jenkins --format "Devices: {{json .HostConfig.Devices}} | GroupAdd: {{json .HostConfig.GroupAdd}} | Privileged: {{.HostConfig.Privileged}}"; docker exec jenkins ls -l /dev/kvm'
Devices: null | GroupAdd: null | Privileged: false
ls: cannot access '/dev/kvm': No such file or directory
```

The `jenkins/jenkins:lts` container has no `/dev/kvm`, no `kvm` group and is
not privileged. The original spike wrongly treated this as the blocker for
the VM tier; in fact only the controller runs in this container, so no
container change is needed for Jenkins builds to use QEMU.

### Resource headroom — the real constraint

- RAM: 62 GiB total, ~10 GiB available, swap 100% used. A VM tier there is
  realistic only as **one small VM (~2 GiB, 1–2 vCPU)**, and even that competes
  with Jenkins itself, buildx builders and vidforge containers running on the
  same box. No parallel VMs.
- Disk: 32 GiB free on `/`. Enough for one qcow2 image plus a cloud image, but
  it does not allow image caching across many runs.

**Conclusion:** CONDITIONAL GO. A QEMU VM can be started from Jenkins `sh`
steps on the host today (`/dev/kvm` + QEMU 8.2.2 / libvirt 10.0.0 /
virt-install all available to the agent user `sysop`); the tier is limited to
one small VM by RAM/swap/disk on this shared box, not by any container
configuration.

## (b) Workstation (`wopr`) — GO

All facts gathered locally, same probe set:

```
$ uname -a
Linux wopr 6.8.0-151-generic #151-Ubuntu SMP PREEMPT_DYNAMIC Wed Nov 11 01:28:36 UTC 2026 x86_64 GNU/Linux
$ ls -l /dev/kvm
crw-rw----+ 1 root kvm 10, 232 Nov 24 19:36 /dev/kvm
$ virsh version
Compiled against library: libvirt 10.0.0 / Using API: QEMU 10.0.0 / Running hypervisor: QEMU 8.2.2
$ qemu-system-x86_64 --version
QEMU emulator version 8.2.2 (Debian 1:8.2.2+ds-0ubuntu1.18)
$ command -v virt-install
/usr/bin/virt-install
$ grep -E 'vmx|svm' /proc/cpuinfo | head -2   # AMD Ryzen 9 3900, 24 threads
flags: ... svm ... npt ... sev sev_es ...
$ df -h /var/lib
/dev/mapper/nvme1n1p3_crypt  928G  692G  234G  75% /
$ free -h
Mem: 125Gi total, 75Gi available (Swap: 15Gi)
$ lsmod | grep -i kvm
kvm_amd 212992 0 / kvm 1404928 1 kvm_amd
```

- AMD Ryzen 9 3900 with `svm` + `npt` (nested page tables); kvm_amd loaded.
- Full toolchain present, generous headroom (24 threads, ~75 GiB RAM, 234 GiB
  disk): a headless VM tier here is a straight GO, several small VMs fit.
- Note: swap is fully used (15 GiB) while buff/cache is 75 GiB — normal memory
  pressure pattern, VM tier unaffected.

## Access / DNS notes (matters for future probes)

- `getent hosts enterprise` → `10.80.2.250` (`enterprise.webmasters.co.at`):
  **stale/wrong**. The actual Jenkins+build host 10.80.2.251 identifies itself as
  `enterprise` in `uname`. 10.80.2.250 refuses connections ("No route to host").
  Use the IP or fix the DNS/A record.
- Workstation has passwordless key-auth SSH to `sysop@10.80.2.251` and
  `root@10.80.2.251` (existing keys, no credentials tried). `jenkins@` is denied.
- `~/agent-memory/reference/boseman-ssh-access` concerns a different host
  (`webmasters` alias → vidforge web box) and was not needed here.
- Jenkins UI (10.80.2.251:8081) remains 403-anonymous; unknown to this spike
  whether Jenkins defines further build agents besides the `build` agent on this
  host (the `build` agent being THIS host is now verified, see the `ps aux`
  evidence above).

## Not verified / risks

- Did not (by rule) create any Jenkins job or modify the jenkins container, so
  the "would QEMU actually start from a Jenkins `sh` step" end-to-end path is
  untested — the verdicts rest on device/library/CPU/agent-process evidence
  above.
- Workstation swap exhaustion does not block VM startup but means OOM risk if
  several VMs are started at once; keep the tier one-VM-per-run.
