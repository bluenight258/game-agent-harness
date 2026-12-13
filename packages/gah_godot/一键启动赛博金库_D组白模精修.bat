@echo off
setlocal EnableExtensions DisableDelayedExpansion
"%~dp0Scripts\launch_demo.cmd" "modality_ablation\cond_d_engine_sync" direct "%~1"
