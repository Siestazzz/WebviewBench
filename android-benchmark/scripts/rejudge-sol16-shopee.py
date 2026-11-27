#!/usr/bin/env python3
"""Retry the Shopee environment-failed Judge without rerunning Test."""
from pathlib import Path
import importlib.util
import os

ROOT=Path(__file__).resolve().parents[1]
os.environ['WVB_RUN_CONFIG']=str(ROOT/'benchmark.deepseek-sol16-resume.yaml')
spec=importlib.util.spec_from_file_location('workflow',ROOT/'scripts/deepseek-sol16-workflow.py')
workflow=importlib.util.module_from_spec(spec)
spec.loader.exec_module(workflow)
code=workflow.stage('judge','59018eea3564491d87c29f14dbe47461',
    'test-claudecode-deepseekv4pro-Shopee-1-8f1c85c8ec09',log_suffix='-shopee-retry')
cleanup=workflow.stage('cleanup',config_path=ROOT/'benchmark.deepseek-sol16.yaml',
    log_suffix='-shopee-retry')
workflow.report('shopee_rejudge_finished',judge_exit_code=code,cleanup_exit_code=cleanup)
