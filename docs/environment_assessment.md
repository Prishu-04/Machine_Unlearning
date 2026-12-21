# PGMU Phase 0 — Environment Assessment (revision 2)

**Date:** 2026-12-21
**Phase:** 0 — environment discovery and feasibility only
**Status:** DRAFT for user review. Nothing was installed, downloaded, or changed by Claude. The only installation that happened was the Tier 1 install you ran yourself (section 2).

Labels: **OBSERVED** (seen in output you pasted, or in a command I ran), **ESTIMATE** (reasoned, not measured), **UNVERIFIED** (not confirmed), **NOT RUN**, **NOT IMPLEMENTED**.

## Revision notes (corrections to revision 1)

1. **Wrong machine.** Revision 1 described Claude's Linux cloud VM. Your computer is a Windows 11 machine, so this revision is based on your own output (screenshots of your Command Prompt, 2026-12-21). The VM facts are kept only in Appendix B.
2. **Specification reading.** Revision 1 said the specification had been read in full. I had not read it with a tool at that point. I read it completely in this revision through the attached Project, and the Mode definitions below are quoted from it.
3. **Python version.** Revision 1 assumed Python 3.13. Your pip downloaded `cp314` wheels, so your Python is 3.14. This is **inferred from wheel names; `python --version` output was not seen.**

---

## 1. Observed facts — your machine

| Item | OBSERVED value | Source |
|---|---|---|
| OS | Microsoft Windows 11 Home Single Language | `systeminfo` |
| RAM | 32,029 MB total; 17,329 MB available at the time | `systeminfo` |
| CPU | AMD Ryzen 7 8840HS w/ Radeon 780M Graphics; 8 cores, 16 logical processors | `Get-CimInstance Win32_Processor` |
| GPU | "AMD Radeon(TM) Graphics", driver 32.0.22050.4002. The CPU name indicates the integrated Radeon 780M. VRAM not observed | `Get-CimInstance Win32_VideoController` |
| NVIDIA / CUDA | `nvidia-smi` is not recognized, so no NVIDIA driver tooling is on PATH | `nvidia-smi` |
| Disk C: | Used 457,089,720,320 bytes (about 425.7 GiB); **free 19,418,861,568 bytes (about 18.1 GiB)** | `Get-PSDrive C` |
| Project folder | `C:\Users\KIIT\Machine_Unlearning`, virtual environment `.venv` active | prompt |
| Git | The folder is already a repository on branch `main`. The visible `git status --short` output lists only `?? requirements.lock.txt` (untracked) | prompt, `git status --short` |
| Hugging Face reachability | HTTP **200** for `https://huggingface.co/api/models/Qwen/Qwen2.5-0.5B-Instruct`. This shows the metadata API is reachable. **Downloading weight files was not tested** | `curl` |
| PyPI reachability | Working: `pip install` downloaded and installed packages | pip output |
| pip | 26.2.1 (the pip upgrade notice reads "26.2.1 -> 26.3.1") | pip output |
| Python | 3.14 (INFERRED from `cp314` wheel names) | pip output |
| SQLite (stdlib) | 3.50.4 | import check |

**Not observed:** exact Python version string, Git version, iGPU memory size, whether `uv` is installed, the full contents of the project folder, whether the folder has a remote.

---

## 2. What is already installed (OBSERVED, run by you)

Commands you ran: `python -m venv .venv`, `.venv\Scripts\activate.bat`, `pip install fastapi==0.168.3 uvicorn==0.58.0 pydantic==2.14.4 numpy==2.5.5 scikit-learn==1.10.0 pytest==9.2.0 pyyaml==6.0.5 httpx==0.29.0`, `pip freeze > requirements.lock.txt`, and the import check.

Result: pip reported "Successfully installed" and the import check printed `imports ok 3.50.4`. Installed versions visible in the output: fastapi 0.168.3, uvicorn 0.58.0, pydantic 2.14.4 (pydantic-core 2.50.5), numpy 2.5.5, scikit-learn 1.10.0, scipy 1.18.1, pytest 9.2.0, pyyaml 6.0.5, httpx 0.29.0, starlette 1.11.2, anyio 4.16.0, joblib 1.6.0, threadpoolctl 3.8.0, plus smaller dependencies.

Not run: `python -m pytest --version`, and any actual test. `requirements.lock.txt` contents were not shown to me.

---

## 3. Dependency check for Mode B packages (my dry run; nothing installed)

I ran `uv pip compile` on the VM targeting Windows and Python 3.14 (`--python-version 3.14 --python-platform windows`) for the Tier 1 packages plus torch, transformers, peft, accelerate and sentence-transformers. The resolver succeeded with **61 pins and 0 nvidia/cuda/triton packages.**

| Package | Resolved version |
|---|---|
| torch | 2.16.0 |
| transformers | 5.27.1 |
| peft | 0.22.0 |
| accelerate | 1.16.0 |
| sentence-transformers | 6.3.0 |
| huggingface-hub | 2.8.0 |
| tokenizers | 0.23.3 |
| safetensors | 0.8.0 |

Wheel availability, read from PyPI metadata:
- torch 2.16.0 has `torch-2.16.0-cp314-cp314-win_amd64.whl` (132 MB), and torch's declared Windows dependencies include no NVIDIA packages. This suggests a CPU build, but that is an inference and is UNVERIFIED until installed and checked with `torch.cuda.is_available()`.
- safetensors 0.8.0 has `cp310-abi3-win_amd64`, and tokenizers 1.0.0 has `cp311-abi3-win_amd64`. Both ABI3 wheels are usable on 3.14.
- transformers, peft, accelerate and sentence-transformers publish pure-Python wheels.

Declared constraints (PyPI metadata): transformers 5.27.1 needs `huggingface-hub>=2.4.0,<3.0`, `tokenizers>=0.23.1,<0.24.0`, `safetensors>=0.8.0`. sentence-transformers 6.3.0 needs `transformers>=5.0.0,<6.0.0`. accelerate 1.16.0 needs `torch>=2.6.0`. peft 0.22.0 leaves transformers unpinned.

**UNVERIFIED:** that these packages import and run together on Python 3.14 on Windows, and that PEFT 0.22.0 works with transformers 5.x. The resolver checks metadata only. The gate in section 6 decides this by running them.

---

## 4. Model facts checked

| Item | What the source states | Source |
|---|---|---|
| Qwen2.5-0.5B-Instruct | apache-2.0 license; `model.safetensors` is 988 MB; repo total about 1,000 MB. Parameter count not stated in the fetched text (UNVERIFIED) | https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/tree/main |
| all-MiniLM-L6-v2 | 22.7M parameters, 384-dimensional vectors, apache-2.0; input beyond 256 word pieces truncated by default | https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2 |
| PEFT `LoraConfig` | Defaults `r=8`, `lora_alpha=8`, `lora_dropout=0.0`, `target_modules=None`; `"all-linear"` is supported | https://huggingface.co/docs/peft/developer_guides/lora (first 100,000 of 148,862 characters read) |
| PEFT lifecycle | `delete_adapter(name)` removes an adapter from the loaded model; `unload()` returns the base model and is not in-place | same |

`delete_adapter` and `unload()` act on memory. They do not delete adapter files, so whole-user deletion must remove files separately and verify absence.

---

## 5. Estimates (not measurements; NOT RUN)

- **Memory:** a 0.5B-parameter model should need on the order of 1–2 GB for weights, depending on precision, plus LoRA gradients and short-sequence activations. That is far below the 17,329 MB available. A measured peak is required before relying on it.
- **Training time:** unknown. CPU-only LoRA on 8 cores for a few dozen short examples is plausibly minutes, but I will not state a figure. Each fact-level deletion triggers a full rebuild, so the figure drives how many experiments are practical.
- **Radeon 780M:** I have not verified any supported PyTorch GPU path for this integrated GPU on Windows. **Treat the project as CPU-only.** Not relying on the iGPU removes a risk.
- **Disk:** about 1.1 GB of model weights (988 MB plus a small embedding model) plus the Python packages. Torch's installed size was not measured. Against 18.1 GiB free this looks adequate but not generous, and the model cache must be kept out of Git.

---

## 6. Mode selection

### Specification definitions (section 9.3)

- **Mode A:** full local adapter experiment, only if resources and time make it realistic.
- **Mode B:** small adapter experiment with a reduced model, small synthetic dataset, minimal epochs, and measured training cost.
- **Mode C:** storage/provenance MVP with the adapter interface and lifecycle tests, reporting model-side training as not executed.

### Selection: **Mode B — provisional, behind a measured gate. Mode C is the automatic fallback.**

Justification:
1. **Not Mode A.** There is no NVIDIA GPU or CUDA, only CPU-only compute is planned, and four days remain before 2026-12-25.
2. **Mode B is plausible.** Hugging Face metadata is reachable, there is 32 GB of RAM with 17 GB free, and 8 cores. A 0.5B model with a tiny dataset fits the specification's description of Mode B.
3. **Not committed.** Training time, memory, model download and Python 3.14 compatibility are all unmeasured, so Mode B is not confirmed until the gate passes.
4. **P0 is mode-independent.** Provenance, scoped retrieval, cache invalidation, deletion, audit and tests need no model, so they proceed identically under either mode.

### Gate for confirming Mode B (my proposals; the threshold needs your agreement)

| # | Check | Pass condition |
|---|---|---|
| G1 | Download Qwen2.5-0.5B-Instruct and all-MiniLM-L6-v2 weights | Files present and load (the API returning 200 is not enough) |
| G2 | Import torch, transformers, peft, sentence-transformers on Python 3.14 | No import errors; `torch.cuda.is_available()` result recorded |
| G3 | Base model generates text; canaries checked absent from base output | Per specification 4.3, any canary the base model already outputs is discarded |
| G4 | Train one tiny LoRA adapter on about 10 synthetic facts | Completes; wall time and peak memory recorded; **rebuild time at most about 5 minutes** (proposed threshold) |
| G5 | Pre-deletion positive control | The adapter recovers at least some trained canaries; otherwise no model-side claim is possible |

Time-box proposal: if the gate has not passed by the end of 2026-12-23, stay in Mode C. If G1–G5 pass, Mode B is confirmed. If any fails, the model-side items remain NOT IMPLEMENTED and are reported that way.

### What each outcome means

| Item | Mode B confirmed | Mode C fallback |
|---|---|---|
| B0, B1, B2 | Feasible | Feasible |
| B4 per-user adapter rebuild; B5 whole-user adapter removal | Feasible (small scale) | B5: file-lifecycle checks only. B4: NOT IMPLEMENTED |
| B3 shared adapter, B6 clean retraining reference | Feasible only if time permits (P2) | NOT IMPLEMENTED |
| H1, H6 | Testable | Testable at storage level |
| H2, H3, H4 | Testable at small scale | Not testable |
| H5, ablation 6 | Includes generation-based and multi-sample tests | Retrieval layer only; multi-sample marked unavailable |
| Ablations 4, 5 | Feasible | NOT IMPLEMENTED |
| Model utility metric | Needs a fixed unrelated task set to be defined | Not applicable |

---

## 7. Feasibility summary

| Question | Verdict | Basis |
|---|---|---|
| Small local embedding model | **Likely feasible; NOT RUN.** Gate G1/G2 | HF reachable, 22.7M parameters |
| Small local instruction model | **Likely feasible; NOT RUN.** Gate G1–G3 | 988 MB weights vs 17 GB free RAM |
| PEFT/LoRA on CPU | **Plausible at Mode B scale; unmeasured.** Gate G4 | Needs timing |
| GPU acceleration via Radeon 780M | **Not planned; UNVERIFIED** | No verified PyTorch path |
| Models of 1B parameters or more | **Not recommended** | Unmeasured training cost, tight schedule |
| Fallback without any model | Feasible now | Mode C |

---

## 8. Dependency recommendations

**Tier 1 — installed and import-checked by you.** Keep as is.

**Tier 2 — for the gate; NOT RUN.** Pin the packages from the section 3 resolution:

```
torch==2.16.0 transformers==5.27.1 peft==0.22.0 accelerate==1.16.0
sentence-transformers==6.3.0 huggingface-hub==2.8.0 tokenizers==0.23.3 safetensors==0.8.0
```

Not recommended initially: pandas (not needed), FAISS (specification says NumPy first), Docker, PostgreSQL, any paid API.

**Python version fallback:** if Python 3.14 produces an import or runtime failure in Tier 2, create a new virtual environment with Python 3.12 or 3.13 and re-resolve. Do this only after observing a failure, because the specification asks for "Python 3.11 or compatible".

**Sources**
- PyPI metadata: https://pypi.org/pypi/torch/json, https://pypi.org/pypi/transformers/json, https://pypi.org/pypi/peft/json, https://pypi.org/pypi/sentence-transformers/json, https://pypi.org/pypi/accelerate/json, https://pypi.org/pypi/safetensors/json, https://pypi.org/pypi/tokenizers/json
- Model cards and PEFT guide linked in section 4

---

## 9. Recommended implementation path

1. SQLite (stdlib) with `PRAGMA foreign_keys=ON` on every connection. Default is OFF; I observed that on the VM's SQLite 3.53.1, and your 3.50.4 was not tested for it.
2. NumPy cosine similarity over vectors stored in SQLite; no FAISS.
3. An `Embedder` interface with a deterministic hashing vectorizer as the default, and MiniLM as an optional implementation after gate G1/G2.
4. A `Responder` interface with an extractive implementation, and a local-LLM implementation after the gate.
5. An adapter manager with an explicit `adapter_training_enabled` flag. Never silently fall back to a shared adapter.
6. Vertical slice first: one fact in, registered artifacts, deletion, verification, value-free report. Then multi-user, sequential and restart checks.
7. Raw run outputs saved as JSON/CSV; tables generated by script.

**Windows-specific design points (my reasoning, UNVERIFIED on this machine until tested):**
- Deleting a file that a process still has open usually fails on Windows. Whole-user deletion must unload the adapter and close SQLite/file handles before removing files, and report a failure explicitly instead of success.
- Keep the Hugging Face cache inside the project (for example via the `HF_HOME` environment variable) in a gitignored folder, so model files do not fill the user profile unexpectedly.
- Use `pathlib` for all paths.

---

## 10. Risks and fallback plan

| Risk | Effect | Mitigation / fallback |
|---|---|---|
| CPU LoRA time unknown | Mode B could consume the schedule | Gate G4 with a time-box; fall back to Mode C |
| Python 3.14 plus torch 2.16, transformers 5.x, peft 0.22 untested together | Import or API failures | Smoke test first; if it fails, try Python 3.12/3.13 |
| HF weight download untested (only API 200 seen) | G1 could fail | Test download early; the user may supply files manually |
| 18.1 GiB free disk | Model plus environment could squeeze other uses | Keep cache in the project, gitignored; monitor free space |
| File locking on Windows | Deletion of loaded adapters or open files fails | Close handles first; treat failure as a partial failure |
| iGPU not usable for training | None, since CPU-only is planned | Do not rely on it |
| Four-day schedule (deadline 2026-12-25) | Scope pressure | P0 first; P2/P3 stay gated |
| Lexical embeddings and extractive responder differ from LLM behavior | Overclaiming | Reports must name the component tested and mark model-side claims NOT IMPLEMENTED in Mode C |
| Git is already active, with `requirements.lock.txt` untracked | Accidental commit of unwanted files | No commits without your instruction; add a `.gitignore` first |

---

## 11. Recommended next commands — NOT RUN (Command Prompt)

Step 1 — read-only checks that I still need:

```bat
python --version
pip --version
git --version
git status
git remote -v
dir
```

Step 2 — Tier 2 install for the gate, **only after your approval** (download size not measured):

```bat
.venv\Scripts\activate.bat
pip install torch==2.16.0 transformers==5.27.1 peft==0.22.0 accelerate==1.16.0 sentence-transformers==6.3.0 huggingface-hub==2.8.0 tokenizers==0.23.3 safetensors==0.8.0
pip freeze > requirements.lock.txt
python -c "import torch, transformers, peft, sentence_transformers; print(torch.__version__, transformers.__version__, peft.__version__, torch.cuda.is_available())"
```

Step 3 — model download. I will not give download commands until I have verified the `huggingface-hub` 2.8.0 command line and Python API against its documentation or the installed package. A gate script will be written in Phase 1, after your approval, and not run until you say so.

Git: no commands are proposed until you decide what to commit. A `.gitignore` covering `.venv/`, `.hf_cache/`, `data/generated/`, `data/indexes/`, `artifacts/adapters/` is recommended.

---

## 12. Decisions needed from you

1. Is Mode B (provisional, with gate G1–G5 and a Mode C fallback) acceptable?
2. Is the proposed rebuild threshold of about 5 minutes and the time-box of 2026-12-23 acceptable, or would you set different limits?
3. May Tier 2 be installed (step 2 above)?
4. May model weights of about 1.1 GB be downloaded for the gate?
5. Should `requirements.lock.txt` be committed, and should a `.gitignore` be added?

---

## Appendix A — Commands actually executed

**By you (from screenshots, 2026-12-21):** the Tier 1 setup commands in section 2, then:

```bat
systeminfo | findstr /B /C:"OS Name" /C:"Total Physical Memory" /C:"Available Physical Memory"
powershell -NoProfile -Command "Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors | Format-List"
powershell -NoProfile -Command "Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion | Format-List"
nvidia-smi
powershell -NoProfile -Command "Get-PSDrive C | Select-Object Used,Free | Format-List"
curl -s -o NUL -w "huggingface api: %{http_code}\n" https://huggingface.co/api/models/Qwen/Qwen2.5-0.5B-Instruct
git status --short
```

**By me (on the cloud VM, read-only):** `uv pip compile req_candidate.in --python-version 3.14 --python-platform windows -o req_win314.txt`; reading wheel lists from saved PyPI JSON (`pypi.org/pypi/<package>/json`). Earlier-revision commands against the VM are in Appendix B. I also read the specification with the Projects tool, and used WebSearch and WebFetch for the model cards and PEFT guide.

## Appendix B — Cloud VM facts (NOT your machine; historical)

Ubuntu 24.04.5, x86_64, Python 3.13.18, 2 vCPU Intel Xeon, 7.8 GiB RAM, no GPU, 61 GB free disk, huggingface.co blocked by the session's network policy. Under those facts Mode C was the only possible choice there. This explains why revision 1 chose Mode C; it does not describe your computer.
