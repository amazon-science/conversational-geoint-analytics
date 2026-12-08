"""Tests for MLOps domain models."""

from fangorn.roots.mlops.training.models.experiments import Experiment, Run, RunStatus
from fangorn.roots.mlops.training.models.registry import (
    ModelStage,
    ModelVersion,
    RegisteredModel,
)


class TestExperimentModels:
    def test_experiment_from_mlflow(self):
        data = {
            "experiment_id": "1",
            "name": "test-experiment",
            "artifact_location": "s3://bucket/artifacts",
            "lifecycle_stage": "active",
            "tags": [{"key": "fangorn.workspace_id", "value": "ws-123"}],
            "creation_time": 1710000000000,
        }
        exp = Experiment.from_mlflow(data)
        assert exp.experiment_id == "1"
        assert exp.name == "test-experiment"
        assert exp.tags["fangorn.workspace_id"] == "ws-123"
        assert exp.creation_time is not None

    def test_run_from_mlflow(self):
        data = {
            "info": {
                "run_id": "abc123",
                "experiment_id": "1",
                "status": "FINISHED",
                "start_time": 1710000000000,
                "end_time": 1710001000000,
                "artifact_uri": "s3://bucket/artifacts/1/abc123",
            },
            "data": {
                "params": [{"key": "n_estimators", "value": "100"}],
                "metrics": [{"key": "accuracy", "value": 0.95, "step": 0}],
                "tags": [{"key": "mlflow.runName", "value": "test-run"}],
            },
        }
        run = Run.from_mlflow(data)
        assert run.run_id == "abc123"
        assert run.status == RunStatus.FINISHED
        assert len(run.params) == 1
        assert run.params[0].key == "n_estimators"
        assert len(run.metrics) == 1
        assert run.metrics[0].value == 0.95
        assert run.tags["mlflow.runName"] == "test-run"

    def test_run_from_mlflow_minimal(self):
        data = {
            "info": {"run_id": "xyz", "status": "RUNNING"},
            "data": {},
        }
        run = Run.from_mlflow(data)
        assert run.run_id == "xyz"
        assert run.status == RunStatus.RUNNING
        assert run.params == []
        assert run.metrics == []


class TestRegistryModels:
    def test_model_version_from_mlflow(self):
        data = {
            "name": "anomaly-detector",
            "version": "3",
            "current_stage": "Production",
            "source": "s3://bucket/artifacts/1/abc/model.pkl",
            "run_id": "abc123",
            "status": "READY",
            "tags": [],
            "creation_timestamp": 1710000000000,
        }
        mv = ModelVersion.from_mlflow(data)
        assert mv.name == "anomaly-detector"
        assert mv.version == "3"
        assert mv.current_stage == ModelStage.PRODUCTION
        assert mv.run_id == "abc123"

    def test_registered_model_from_mlflow(self):
        data = {
            "name": "anomaly-detector",
            "description": "Detects anomalous vessel behavior",
            "tags": [{"key": "domain", "value": "maritime"}],
            "latest_versions": [
                {
                    "name": "anomaly-detector",
                    "version": "1",
                    "current_stage": "Production",
                    "tags": [],
                }
            ],
            "creation_timestamp": 1710000000000,
        }
        rm = RegisteredModel.from_mlflow(data)
        assert rm.name == "anomaly-detector"
        assert rm.description == "Detects anomalous vessel behavior"
        assert rm.tags["domain"] == "maritime"
        assert len(rm.latest_versions) == 1
        assert rm.latest_versions[0].current_stage == ModelStage.PRODUCTION
