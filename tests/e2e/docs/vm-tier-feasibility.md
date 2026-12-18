# VM-Tier Feasibility Spike: QEMU/KVM headless for viswall e2e enforcement

Read-only spike, 2026-12-19. Question: can a per-run QEMU/KVM VM tier run headless
on (a) the Jenkins build node and (b) the Linux workstation?

Verdicts:

| Target | Verdict | One-line reason |
|--------|---------|-----------------|
| Jenkins build node (10.80.2.251, `enterprise`) | **NO-GO (as configured)** | Host is fully capable, but the `jenkins/jenkins:lts` container that runs the `build` agent has no `/dev/kvm` and no `kvm` group. Needs a container config change to become GO. |
| Workstation (`wopr`, this box) | **GO** | kvm_amd loaded, `/dev/kvm` present, QEMU 8.2.2 + libvirt 10.0.0 + virt-install installed, `svm` CPU flag, 234G disk free, ~75G RAM available. |

Named fallback for the Jenkins NO-GO: **systemd-in-Docker spike** — it runs inside
the current Jenkins container with zero infrastructure changes. The alternative
"make Jenkins GO" path is recreating the Jenkins container with
`--device /dev/kvm --group-add <kvm-gid>`; that is an infra change requiring
explicit user approval, out of scope for this spike.

---

## (a) Jenkins build node — NO-GO (as configured)

The `build` agent (per `ci/jenkins/Jenkinsfile`, "enterprise host, docker-backed
test sidecars") runs on 10.80.2.251. SSH from the workstation works with existing
key auth as `sysop` (also as `root`); `jenkins@` is denied. Jenkins itself is the
`jenkins/jenkins:lts` Docker container on this host (`slaveAgentPort=50000`).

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

### Container path — the blocker

```
$ ssh sysop@10.80.2.251 'docker inspect jenkins --format "Devices: {{json .HostConfig.Devices}} | GroupAdd: {{json .HostConfig.GroupAdd}} | Privileged: {{.HostConfig.Privileged}}"; docker exec jenkins ls -l /dev/kvm'
Devices: null | GroupAdd: null | Privileged: false
ls: cannot access '/dev/kvm': No such file or directory
```

The `build` agent executes inside this container, so a QEMU VM tier cannot start
there today: no `/dev/kvm` device, no `kvm` group, not privileged.

### Resource headroom on the Jenkins host

- RAM: 62 GiB total, ~10 GiB available, swap 100% used. A VM tier there is
  realistic only as **one small VM (~2 GiB, 1–2 vCPU)**, and even that competes
  with Jenkins itself, buildx builders and vidforge containers running on the
  same box.
- Disk: 32 GiB free on `/`. Enough for one qcow2 image plus a cloud image, but
  it does not allow image caching across many runs.

**Conclusion:** NO-GO as configured. Host hardware/software is not the problem;
the Jenkins container config is. Fallback: systemd-in-Docker spike (no infra
change), or the `--device /dev/kvm --group-add kvm` container recreation if the
user approves the infra change — but RAM/swap pressure on this shared box argues
for the systemd-in-Docker fallback, not for adding VMs here.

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
  host. The Jenkinsfile comment plus the `buildx_buildkit_viswall-builder0`
  container on .251 make it very likely the `build` agent IS this host, but that
  is inference, not verified from the Jenkins API.

## Not verified / risks

- Did not (by rule) create any Jenkins job or modify the jenkins container, so
  the "would QEMU actually start inside a corrected container" end-to-end path is
  untested — the verdicts rest on device/library/CPU evidence above.
- Jenkins `build` agent location is inferred from the Jenkinsfile comment and the
  viswall buildx container on .251, not read from the Jenkins node config (API
  needs auth).
- Workstation swap exhaustion does not block VM startup but means OOM risk if
  several VMs are started at once; keep the tier one-VM-per-run.
