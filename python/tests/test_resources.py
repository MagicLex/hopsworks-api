#
#   Copyright 2024 Hopsworks AB
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.
#

import copy

import pytest
from hsml import resources


class TestResources:
    # Resources

    def test_from_response_json_cpus(self, backend_fixtures):
        # Arrange
        json = backend_fixtures["resources"]["get_only_cores"]["response"]

        # Act
        r = resources.Resources.from_response_json(json)

        # Assert
        assert r.cores == json["cores"]
        assert r.memory is None
        assert r.gpus is None

    def test_from_response_json_memory(self, backend_fixtures):
        # Arrange
        json = backend_fixtures["resources"]["get_only_memory"]["response"]

        # Act
        r = resources.Resources.from_response_json(json)

        # Assert
        assert r.cores is None
        assert r.memory is json["memory"]
        assert r.gpus is None

    def test_from_response_json_gpus(self, backend_fixtures):
        # Arrange
        json = backend_fixtures["resources"]["get_only_gpus"]["response"]

        # Act
        r = resources.Resources.from_response_json(json)

        # Assert
        assert r.cores is None
        assert r.memory is None
        assert r.gpus == json["gpus"]

    def test_from_response_json_cores_and_memory(self, backend_fixtures):
        # Arrange
        json = backend_fixtures["resources"]["get_cores_and_memory"]["response"]

        # Act
        r = resources.Resources.from_response_json(json)

        # Assert
        assert r.cores == json["cores"]
        assert r.memory == json["memory"]
        assert r.gpus is None

    def test_from_response_json_cores_and_gpus(self, backend_fixtures):
        # Arrange
        json = backend_fixtures["resources"]["get_cores_and_gpus"]["response"]

        # Act
        r = resources.Resources.from_response_json(json)

        # Assert
        assert r.cores == json["cores"]
        assert r.memory is None
        assert r.gpus == json["gpus"]

    def test_from_response_json_memory_and_gpus(self, backend_fixtures):
        # Arrange
        json = backend_fixtures["resources"]["get_memory_and_gpus"]["response"]

        # Act
        r = resources.Resources.from_response_json(json)

        # Assert
        assert r.cores is None
        assert r.memory == json["memory"]
        assert r.gpus == json["gpus"]

    def test_from_response_json_cores_memory_and_gpus(self, backend_fixtures):
        # Arrange
        json = backend_fixtures["resources"]["get_cores_memory_and_gpus"]["response"]

        # Act
        r = resources.Resources.from_response_json(json)

        # Assert
        assert r.cores == json["cores"]
        assert r.memory == json["memory"]
        assert r.gpus == json["gpus"]
        assert r.disk is None

    def test_from_response_json_disk(self, backend_fixtures):
        # Arrange
        json = backend_fixtures["resources"]["get_cores_memory_gpus_and_disk"][
            "response"
        ]

        # Act
        r = resources.Resources.from_response_json(json)

        # Assert
        assert r.cores == json["cores"]
        assert r.memory == json["memory"]
        assert r.gpus == json["gpus"]
        assert r.disk == json["diskGb"]

    def test_from_json_user_dict_disk(self):
        # Act
        r = resources.Resources.from_json({"cores": 1, "memory": 2, "disk": 20})

        # Assert
        assert r.disk == 20

    def test_to_dict_without_disk(self):
        # Act
        d = resources.Resources(1, 1024, 0).to_dict()

        # Assert
        assert d == {"cores": 1, "memory": 1024, "gpus": 0}

    def test_to_dict_with_disk(self):
        # Act
        d = resources.Resources(1, 1024, 0, disk=20).to_dict()

        # Assert
        assert d == {"cores": 1, "memory": 1024, "gpus": 0, "diskGb": 20}

    def test_repr_disk(self):
        # Act
        r = repr(resources.Resources(1, 1024, 0, disk=20))

        # Assert
        assert r == "Resources(cores: 1, memory: 1024, gpus: 0, disk: 20)"

    # ComponentResources

    # - from response json

    def test_from_response_json_component_resources(self, mocker):
        # Arrange
        res = {"something": "here"}
        json_decamelized = {"key": "value"}
        mock_humps_decamelize = mocker.patch(
            "humps.decamelize", return_value=json_decamelized
        )
        mock_from_json = mocker.patch(
            "hsml.resources.ComponentResources.from_json",
            return_value="from_json_result",
        )

        # Act
        result = resources.ComponentResources.from_response_json(res)

        # Assert
        assert result == "from_json_result"
        mock_humps_decamelize.assert_called_once_with(res)
        mock_from_json.assert_called_once_with(json_decamelized)

    # - constructor

    def test_constructor_component_resources_default(self):
        # Act
        pr = resources.PredictorResources(num_instances=1)

        # Assert
        assert pr.requests is None
        assert pr.limits is None

    def test_constructor_component_resources(self, backend_fixtures):
        # Arrange
        json = backend_fixtures["resources"][
            "get_component_resources_num_instances_requests_and_limits"
        ]["response"]

        # Act
        expected = copy.deepcopy(json)
        pr = resources.PredictorResources(
            num_instances=json["num_instances"],
            requests=json["requests"],
            limits=json["limits"],
        )

        # Assert
        assert pr.num_instances == expected["num_instances"]
        assert pr.requests.to_dict() == expected["requests"]
        assert pr.limits.to_dict() == expected["limits"]

    # - to dict

    @pytest.mark.parametrize(
        "cls,key",
        [
            (resources.PredictorResources, "predictorResources"),
            (resources.TransformerResources, "transformerResources"),
        ],
    )
    def test_to_dict_unset_is_omitted(self, cls, key):
        assert cls(num_instances=1).to_dict()[key] == {}

    @pytest.mark.parametrize(
        "cls,key",
        [
            (resources.PredictorResources, "predictorResources"),
            (resources.TransformerResources, "transformerResources"),
        ],
    )
    def test_to_dict_sends_each_half_as_given(self, cls, key):
        requests = {"cores": 0.5, "memory": 64, "gpus": 0}
        limits = {"cores": 1, "memory": 128}

        both = cls(requests=dict(requests), limits=dict(limits)).to_dict()[key]
        only_limits = cls(limits=dict(limits)).to_dict()[key]
        only_requests = cls(requests=dict(requests)).to_dict()[key]

        assert both == {"requests": requests, "limits": limits}
        assert only_limits == {"limits": limits}
        assert only_requests == {"requests": requests}

    def test_to_dict_omits_unset_fields_of_a_half(self):
        pr = resources.PredictorResources(limits=resources.Resources(memory=3072))

        assert pr.to_dict()["predictorResources"] == {"limits": {"memory": 3072}}

    def test_read_back_to_dict_keeps_backend_values(self, backend_fixtures):
        json = backend_fixtures["resources"][
            "get_component_resources_requested_instances_and_predictor_resources"
        ]["response"]

        expected = copy.deepcopy(json["predictor_resources"])

        pr = resources.PredictorResources.from_response_json(json)

        assert pr.to_dict()["predictorResources"] == expected

    def test_num_instances_property_warns(self):
        pr = resources.PredictorResources(num_instances=1)

        with pytest.warns(DeprecationWarning, match="num_instances"):
            _ = pr.num_instances

        with pytest.warns(DeprecationWarning, match="num_instances"):
            pr.num_instances = 2

    # - extract fields from json

    def test_extract_fields_from_json_component_resources_with_key(
        self, backend_fixtures
    ):
        # Arrange
        json = backend_fixtures["resources"][
            "get_component_resources_requested_instances_and_predictor_resources"
        ]["response"]
        copy_json = copy.deepcopy(json)
        resources.ComponentResources.RESOURCES_CONFIG_KEY = "predictor_resources"
        resources.ComponentResources.NUM_INSTANCES_KEY = "requested_instances"

        # Act
        kwargs = resources.ComponentResources.extract_fields_from_json(copy_json)

        # Assert
        assert kwargs["num_instances"] == json["requested_instances"]
        assert isinstance(kwargs["requests"], resources.Resources)
        assert (
            kwargs["requests"].cores == json["predictor_resources"]["requests"]["cores"]
        )
        assert (
            kwargs["requests"].memory
            == json["predictor_resources"]["requests"]["memory"]
        )
        assert (
            kwargs["requests"].gpus == json["predictor_resources"]["requests"]["gpus"]
        )
        assert isinstance(kwargs["limits"], resources.Resources)
        assert kwargs["limits"].cores == json["predictor_resources"]["limits"]["cores"]
        assert (
            kwargs["limits"].memory == json["predictor_resources"]["limits"]["memory"]
        )
        assert kwargs["limits"].gpus == json["predictor_resources"]["limits"]["gpus"]

    def test_extract_fields_from_json_component_resources(
        self, mocker, backend_fixtures
    ):
        # Arrange
        json = backend_fixtures["resources"][
            "get_component_resources_requested_instances_and_predictor_resources_alternative"
        ]["response"]
        copy_json = copy.deepcopy(json)
        resources.ComponentResources.RESOURCES_CONFIG_KEY = "predictor_resources"
        resources.ComponentResources.NUM_INSTANCES_KEY = "requested_instances"

        # Act
        kwargs = resources.ComponentResources.extract_fields_from_json(copy_json)

        # Assert
        assert kwargs["num_instances"] == json["num_instances"]
        assert isinstance(kwargs["requests"], resources.Resources)
        assert kwargs["requests"].cores == json["resources"]["requests"]["cores"]
        assert kwargs["requests"].memory == json["resources"]["requests"]["memory"]
        assert kwargs["requests"].gpus == json["resources"]["requests"]["gpus"]
        assert isinstance(kwargs["limits"], resources.Resources)
        assert kwargs["limits"].cores == json["resources"]["limits"]["cores"]
        assert kwargs["limits"].memory == json["resources"]["limits"]["memory"]
        assert kwargs["limits"].gpus == json["resources"]["limits"]["gpus"]

    def test_extract_fields_from_json_component_resources_flatten(
        self, backend_fixtures
    ):
        # Arrange
        json = backend_fixtures["resources"][
            "get_component_resources_num_instances_requests_and_limits"
        ]["response"]
        copy_json = copy.deepcopy(json)
        resources.ComponentResources.RESOURCES_CONFIG_KEY = "predictor_resources"
        resources.ComponentResources.NUM_INSTANCES_KEY = "requested_instances"

        # Act
        kwargs = resources.ComponentResources.extract_fields_from_json(copy_json)

        # Assert
        assert kwargs["num_instances"] == json["num_instances"]
        assert isinstance(kwargs["requests"], resources.Resources)
        assert kwargs["requests"].cores == json["requests"]["cores"]
        assert kwargs["requests"].memory == json["requests"]["memory"]
        assert kwargs["requests"].gpus == json["requests"]["gpus"]
        assert isinstance(kwargs["limits"], resources.Resources)
        assert kwargs["limits"].cores == json["limits"]["cores"]
        assert kwargs["limits"].memory == json["limits"]["memory"]
        assert kwargs["limits"].gpus == json["limits"]["gpus"]

    # - disk

    def test_constructor_component_resources_default_no_disk(self):
        # Act
        pr = resources.PredictorResources(num_instances=1)

        # Assert
        assert pr.requests is None
        assert pr.limits is None
        assert pr.to_dict()["predictorResources"] == {}

    def test_constructor_component_resources_disk_limit(self):
        # Act
        pr = resources.PredictorResources(
            num_instances=1,
            requests=resources.Resources(1, 1024, 0),
            limits={"cores": 2, "memory": 2048, "gpus": 0, "disk": 20},
        )

        # Assert
        assert pr.requests.disk is None
        assert pr.limits.disk == 20
        payload = pr.to_dict()["predictorResources"]
        assert "diskGb" not in payload["requests"]
        assert payload["limits"]["diskGb"] == 20

    def test_constructor_component_resources_disk_request_refused(self):
        # Act and Assert
        with pytest.raises(ValueError, match="only be set on resource limits"):
            resources.TransformerResources(
                num_instances=1, requests=resources.Resources(1, 1024, 0, disk=20)
            )

    # - hopsfs mount

    def test_constructor_component_resources_default_no_hopsfs_mount(self):
        # Act
        pr = resources.PredictorResources(num_instances=1)

        # Assert
        assert pr.hopsfs_mount is None
        assert "hopsfsMountConfig" not in pr.to_dict()["predictorResources"]

    def test_constructor_component_resources_hopsfs_mount(self):
        # Act
        pr = resources.PredictorResources(
            num_instances=1,
            hopsfs_mount={"cores": 0.5, "memory": 1024, "namenode_connections": 4},
        )

        # Assert
        assert pr.hopsfs_mount == {
            "cores": 0.5,
            "memory": 1024,
            "namenode_connections": 4,
        }
        assert pr.to_dict()["predictorResources"]["hopsfsMountConfig"] == {
            "cores": 0.5,
            "memory": 1024,
            "namenodeConnections": 4,
        }

    def test_constructor_component_resources_hopsfs_mount_partial(self):
        # Act
        tr = resources.TransformerResources(
            num_instances=1, hopsfs_mount={"cores": 0.5}
        )

        # Assert
        assert tr.to_dict()["transformerResources"]["hopsfsMountConfig"] == {
            "cores": 0.5
        }

    def test_constructor_component_resources_hopsfs_mount_empty_resets(self):
        # Act
        pr = resources.PredictorResources(num_instances=1, hopsfs_mount={"cores": None})
        tr = resources.TransformerResources(num_instances=1, hopsfs_mount={})

        # Assert
        assert pr.to_dict()["predictorResources"]["hopsfsMountConfig"] == {}
        assert tr.to_dict()["transformerResources"]["hopsfsMountConfig"] == {}

    def test_constructor_component_resources_hopsfs_mount_unknown_key_refused(self):
        # Act and Assert
        with pytest.raises(
            ValueError, match="allowed keys are cores, memory, namenode_connections"
        ):
            resources.PredictorResources(num_instances=1, hopsfs_mount={"cpu": 0.5})

    def test_constructor_component_resources_hopsfs_mount_non_dict_refused(self):
        # Act and Assert
        with pytest.raises(ValueError, match="must be a dictionary"):
            resources.TransformerResources(num_instances=1, hopsfs_mount=0.5)

    def test_component_resources_hopsfs_mount_setter(self):
        # Arrange
        pr = resources.PredictorResources(num_instances=1)

        # Act
        pr.hopsfs_mount = {"memory": 2048}

        # Assert
        assert pr.to_dict()["predictorResources"]["hopsfsMountConfig"] == {
            "memory": 2048
        }
        with pytest.raises(ValueError, match="Unknown HopsFS mount keys"):
            pr.hopsfs_mount = {"disk": 1}
        pr.hopsfs_mount = None
        assert "hopsfsMountConfig" not in pr.to_dict()["predictorResources"]

    def test_repr_component_resources_hopsfs_mount(self):
        # Act
        r = repr(resources.PredictorResources(1, hopsfs_mount={"cores": 0.5}))

        # Assert
        assert r.endswith("hopsfs_mount: {'cores': 0.5})")

    def test_from_json_predictor_resources_user_dict_hopsfs_mount(self):
        # Act
        r = resources.PredictorResources.from_json(
            {
                "num_instances": 1,
                "limits": {"cores": 2, "memory": 2048, "gpus": 0},
                "hopsfs_mount": {"cores": 0.5, "namenode_connections": 2},
            }
        )

        # Assert
        assert r.limits.cores == 2
        assert r.to_dict()["predictorResources"]["hopsfsMountConfig"] == {
            "cores": 0.5,
            "namenodeConnections": 2,
        }

    def test_from_json_transformer_resources_user_dict_hopsfs_mount(self):
        # Act
        r = resources.TransformerResources.from_json(
            {"num_instances": 1, "hopsfs_mount": {"memory": 1024}}
        )

        # Assert
        assert r.to_dict()["transformerResources"]["hopsfsMountConfig"] == {
            "memory": 1024
        }

    # PredictorResources

    def test_from_response_json_predictor_resources(self, backend_fixtures):
        json = backend_fixtures["resources"][
            "get_component_resources_num_instances_requests_and_limits"
        ]["response"]

        # Act
        r = resources.PredictorResources.from_response_json(json)

        # Assert
        assert r.num_instances == json["num_instances"]
        assert r.requests.cores == json["requests"]["cores"]
        assert r.requests.memory == json["requests"]["memory"]
        assert r.requests.gpus == json["requests"]["gpus"]
        assert r.limits.cores == json["limits"]["cores"]
        assert r.limits.memory == json["limits"]["memory"]
        assert r.limits.gpus == json["limits"]["gpus"]

    def test_from_response_json_predictor_resources_specific_keys(
        self, backend_fixtures
    ):
        json = backend_fixtures["resources"][
            "get_component_resources_requested_instances_and_predictor_resources"
        ]["response"]

        # Act
        r = resources.PredictorResources.from_response_json(json)

        # Assert
        assert r.num_instances == json["requested_instances"]
        assert r.requests.cores == json["predictor_resources"]["requests"]["cores"]
        assert r.requests.memory == json["predictor_resources"]["requests"]["memory"]
        assert r.requests.gpus == json["predictor_resources"]["requests"]["gpus"]
        assert r.limits.cores == json["predictor_resources"]["limits"]["cores"]
        assert r.limits.memory == json["predictor_resources"]["limits"]["memory"]
        assert r.limits.gpus == json["predictor_resources"]["limits"]["gpus"]

    def test_from_response_json_predictor_resources_disk_round_trip(self):
        json = {
            "requestedInstances": 1,
            "predictorResources": {
                "requests": {"cores": 1, "memory": 1024, "gpus": 0},
                "limits": {"cores": 2, "memory": 2048, "gpus": 0, "diskGb": 40},
            },
        }

        # Act
        r = resources.PredictorResources.from_response_json(json)

        # Assert
        assert r.limits.disk == 40
        assert r.requests.disk is None
        sent = r.to_dict()["predictorResources"]
        assert sent["limits"]["diskGb"] == 40
        assert "diskGb" not in sent["requests"]

    def test_from_response_json_predictor_resources_hopsfs_mount_round_trip(self):
        json = {
            "requestedInstances": 1,
            "predictorResources": {
                "requests": {"cores": 1, "memory": 1024, "gpus": 0},
                "limits": {"cores": 2, "memory": 2048, "gpus": 0},
                "hopsfsMountConfig": {
                    "memory": 1024,
                    "cores": 0.5,
                    "namenodeConnections": 4,
                },
            },
        }

        # Act
        r = resources.PredictorResources.from_response_json(json)

        # Assert
        assert r.hopsfs_mount == {
            "memory": 1024,
            "cores": 0.5,
            "namenode_connections": 4,
        }
        sent = r.to_dict()["predictorResources"]
        assert (
            sent["hopsfsMountConfig"] == json["predictorResources"]["hopsfsMountConfig"]
        )

    def test_from_response_json_predictor_resources_hopsfs_mount_unknown_key_ignored(
        self,
    ):
        json = {
            "requestedInstances": 1,
            "predictorResources": {
                "requests": {"cores": 1, "memory": 1024, "gpus": 0},
                "limits": {"cores": 2, "memory": 2048, "gpus": 0},
                "hopsfsMountConfig": {"cores": 0.5, "addedLater": 1},
            },
        }

        # Act
        r = resources.PredictorResources.from_response_json(json)

        # Assert
        assert r.hopsfs_mount == {"cores": 0.5}

    def test_from_response_json_predictor_resources_hopsfs_mount_only_unknown_keys_kept(
        self,
    ):
        json = {
            "requestedInstances": 1,
            "predictorResources": {
                "requests": {"cores": 1, "memory": 1024, "gpus": 0},
                "limits": {"cores": 2, "memory": 2048, "gpus": 0},
                "hopsfsMountConfig": {"addedLater": 1},
            },
        }

        # Act
        r = resources.PredictorResources.from_response_json(json)

        # Assert
        assert r.hopsfs_mount is None
        assert "hopsfsMountConfig" not in r.to_dict()["predictorResources"]

    def test_constructor_component_resources_hopsfs_mount_is_copied(self):
        # Arrange
        hopsfs_mount = {"cores": 0.5}

        # Act
        r = resources.PredictorResources(hopsfs_mount=hopsfs_mount)
        hopsfs_mount["unknown"] = 1

        # Assert
        assert r.hopsfs_mount == {"cores": 0.5}

    # TransformerResources

    def test_from_response_json_transformer_resources_disk_round_trip(self):
        json = {
            "requestedInstances": 1,
            "transformerResources": {
                "requests": {"cores": 1, "memory": 1024, "gpus": 0},
                "limits": {"cores": 2, "memory": 2048, "gpus": 0, "diskGb": 5},
            },
        }

        # Act
        r = resources.TransformerResources.from_response_json(json)

        # Assert
        assert r.limits.disk == 5
        assert r.requests.disk is None
        sent = r.to_dict()["transformerResources"]
        assert sent["limits"]["diskGb"] == 5
        assert "diskGb" not in sent["requests"]

    def test_from_response_json_transformer_resources_hopsfs_mount_round_trip(self):
        json = {
            "requestedInstances": 1,
            "transformerResources": {
                "requests": {"cores": 1, "memory": 1024, "gpus": 0},
                "limits": {"cores": 2, "memory": 2048, "gpus": 0},
                "hopsfsMountConfig": {"namenodeConnections": 2},
            },
        }

        # Act
        r = resources.TransformerResources.from_response_json(json)

        # Assert
        assert r.hopsfs_mount == {"namenode_connections": 2}
        sent = r.to_dict()["transformerResources"]
        assert sent["hopsfsMountConfig"] == {"namenodeConnections": 2}

    def test_from_response_json_transformer_resources(self, backend_fixtures):
        json = backend_fixtures["resources"][
            "get_component_resources_num_instances_requests_and_limits"
        ]["response"]

        # Act
        r = resources.TransformerResources.from_response_json(json)

        # Assert
        assert r.num_instances == json["num_instances"]
        assert r.requests.cores == json["requests"]["cores"]
        assert r.requests.memory == json["requests"]["memory"]
        assert r.requests.gpus == json["requests"]["gpus"]
        assert r.limits.cores == json["limits"]["cores"]
        assert r.limits.memory == json["limits"]["memory"]
        assert r.limits.gpus == json["limits"]["gpus"]

    def test_from_response_json_transformer_resources_specific_keys(
        self, backend_fixtures
    ):
        json = backend_fixtures["resources"][
            "get_component_resources_requested_instances_and_transformer_resources"
        ]["response"]

        # Act
        r = resources.TransformerResources.from_response_json(json)

        # Assert
        assert r.num_instances == json["requested_transformer_instances"]
        assert r.requests.cores == json["transformer_resources"]["requests"]["cores"]
        assert r.requests.memory == json["transformer_resources"]["requests"]["memory"]
        assert r.requests.gpus == json["transformer_resources"]["requests"]["gpus"]
        assert r.limits.cores == json["transformer_resources"]["limits"]["cores"]
        assert r.limits.memory == json["transformer_resources"]["limits"]["memory"]
        assert r.limits.gpus == json["transformer_resources"]["limits"]["gpus"]

    def test_from_response_json_transformer_resources_without_limits(
        self, backend_fixtures
    ):
        json = backend_fixtures["resources"][
            "get_component_resources_num_instances_and_requests"
        ]["response"]

        # Act
        r = resources.TransformerResources.from_response_json(json)

        # Assert
        assert r.num_instances == json["num_instances"]
        assert r.requests.cores == json["requests"]["cores"]
        assert r.requests.memory == json["requests"]["memory"]
        assert r.requests.gpus == json["requests"]["gpus"]
        assert r.limits is None
