# shared utilities of all sub-projects. import from the package top level
# (from aws_utils import xxx), never from the internal modules, so the
# internal file layout can change without touching sub-projects.
# inventory + usage: /doc/aws_oa_impl.md#shared-utilities-aws_utils
#
# sub-project scripts make this package importable by inserting the project
# root into sys.path before the import:
#
#   sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
#   from aws_utils import table_ensure, ...

from pathlib import Path

from aws_utils.config_util import (
    aws_client_make,
    config_gen_load,
    config_gen_save,
    config_load,
    dict_update_deep,
)
from aws_utils.dynamodb_util import (
    table_delete,
    table_ensure,
    table_ttl_ensure,
)
from aws_utils.http_api_util import (
    api_route_ensure,
    api_stage_ensure,
    api_stage_throttle_ensure,
    http_api_delete,
    http_api_ensure,
    http_api_find,
    jwt_authorizer_ensure,
    lambda_integration_ensure,
)
from aws_utils.id_util import (
    ID_CHARS,
    ID_LENGTH,
    PATH_ID_UTIL,
    id_generate,
    id_ms48_generate,
    id_ms48_is,
    id_ms48_time_get,
)
from aws_utils.lambda_util import (
    TRUST_POLICY_LAMBDA,
    lambda_async_retry_ensure,
    lambda_delete,
    lambda_function_ensure,
    lambda_invoke_permission_ensure,
    lambda_invoke_permission_remove,
    lambda_permission_ensure,
    lambda_log_group_delete,
    lambda_role_delete,
    lambda_role_ensure,
    lambda_zip_build,
)
from aws_utils.lambda_dep_util import dep_dir_ensure
from aws_utils.scheduler_util import (
    schedule_group_delete,
    schedule_group_ensure,
    schedule_name_list,
    scheduler_role_ensure,
)
from aws_utils.s3_util import (
    bucket_delete,
    bucket_ensure,
    bucket_objects_delete,
    bucket_policy_ensure,
)
from aws_utils.cloudfront_util import (
    OAC_CONFIG_S3,
    distribution_config_merge,
    distribution_disable,
    distribution_ensure,
    distribution_find,
    distribution_list_by_comment,
    distribution_list_delete,
    distribution_managed_get,
    distribution_tag_ensure,
    function_delete,
    function_ensure,
    function_test,
    invalidation_create,
    key_value_store_delete,
    key_value_store_ensure,
    oac_delete,
    oac_ensure,
    oac_find,
)
from aws_utils.websocket_api_util import (
    websocket_api_ensure,
    websocket_endpoint_build,
    websocket_lambda_integration_ensure,
    websocket_route_ensure,
    websocket_stage_ensure,
)
from aws_utils.client_instance_util import (
    CLIENT_INSTANCE_CORS_HEADER,
    CLIENT_INSTANCE_HEADER,
    PATH_CLIENT_INSTANCE_UTIL,
    actor_build,
    client_instance_id_is,
    client_instance_id_read,
)
from aws_utils.notify_channel_util import (
    PATH_NOTIFY_CHANNEL_UTIL,
    NotifyChannel,
    NotifyTableMemory,
    PosterMemory,
)
from aws_utils.distribution_config_util import (
    CACHE_POLICY_CACHING_OPTIMIZED,
    PATH_DISTRIBUTION_CONFIG_UTIL,
    RESPONSE_HEADERS_POLICY_SECURITY_HEADERS,
    distribution_config_build,
)
from aws_utils.time_text_util import (
    PATH_TIME_TEXT_UTIL,
    time_text_get,
    time_zone_parse,
)
from aws_utils.user_identity_util import (
    AUTH_SYSTEM_COGNITO,
    AUTH_SYSTEM_GOOGLE,
    COUNTER_SIGN_UP,
    claims_is_federated,
    counter_add,
    counter_get,
    identity_link,
    identity_unlink,
    MFA_ACCESS_OK,
    MFA_ACCESS_SETUP_REQUIRED,
    MFA_ACCESS_SIGN_IN_REQUIRED,
    PATH_USER_IDENTITY_UTIL,
    STATUS_ACTIVE,
    STATUS_DISABLED,
    allowance_name_read,
    allowance_parse,
    allowance_set,
    allowance_value_read,
    auth_id_build,
    claims_auth_time_ms,
    mfa_access_get,
    mfa_refusal_get,
    profile_get,
    profile_parse,
    user_cache_clear,
    user_ensure,
    user_id_find,
    user_resolve,
)
# the shared config of a deployment (/_doc_page_config): sections written by its ensure
# script, read by every service while it runs. standalone, zipped into lambdas
from aws_utils.shared_config_util import (
    PATH_SHARED_CONFIG_UTIL,
    SECTION_ACCESS,
    SECTION_SIGN_UP,
    SharedConfig,
    section_delete,
    shared_config_from_env,
    section_history_list,
    section_name_list,
    section_reader_dynamo,
    section_reader_static,
    section_row_get,
    section_write,
)
# the rules the shared config holds, pure: who a service serves, who may register.
# standalone, zipped into lambdas
from aws_utils.access_rule_util import (
    ACCESS_CONFIG_ANY,
    LEVEL_LIST,
    LEVEL_SYSTEM,
    LEVEL_USE,
    PATH_ACCESS_RULE_UTIL,
    access_decide,
    access_from_config,
    access_read,
    access_role_all_list,
    access_role_list,
    access_section_read,
)
from aws_utils.signup_policy_util import (
    PATH_SIGNUP_POLICY_UTIL,
    signup_decide,
    signup_policy_read,
    signup_refusal_text,
    signup_way_list,
)
# the frame of a service of react-doc's remote backend and its door in lambda.
# both import the other standalone modules by their top level names, as a
# lambda has them: only their paths are named here, for the zip of a backend
PATH_REMOTE_SERVICE_UTIL = Path(__file__).resolve().parent / "remote_service_util.py"
# the keys of a service (what a program asks some routes with, as an account): used by the frame
PATH_REMOTE_KEY_UTIL = Path(__file__).resolve().parent / "remote_key_util.py"
PATH_LAMBDA_DOOR_UTIL = Path(__file__).resolve().parent / "lambda_door_util.py"
# the frame of a provider of the backend service subsystem (/_doc_page_service): what turns an event of the
# subsystem into a call of a service script. it imports service_define.py of react-doc by its top
# level name, so only its path is named here, for the zip of a provider
PATH_SERVICE_PROVIDER_UTIL = Path(__file__).resolve().parent / "service_provider_util.py"
# something done once at a moment (a schedule of eventbridge scheduler made at run time). standalone,
# zipped into lambdas; named by its path only, like the frame of a provider
PATH_SCHEDULE_ONCE_UTIL = Path(__file__).resolve().parent / "schedule_once_util.py"
# how a script asks a route at the maintenance door of a deployed service, and a
# service of the backend one of another service (the door between subsystems)
from aws_utils.lambda_door_util import maintain_invoke, peer_invoke
from aws_utils.script_util import (
    TestFail,
    check,
    check_count,
    delete_confirm,
    denied_list,
    denied_parse,
    denied_policy_build,
    denied_record,
    denied_report,
    step,
    step_try,
    timestamp_make,
    timestamp_resource_make,
)
# the description of an architecture for react-doc's DiagramAwsArchitecture (describe_architect.py of a sub-project)
from aws_utils.describe_util import describe_main, description_merge, doc_block_write
# cognito as a person uses it, and the throwaway users of test and check scripts
from aws_utils.cognito_person_util import (
    CognitoRefusal,
    cognito_public_call,
    mfa_turn_on,
    password_make,
    pool_user_get,
    pool_user_make,
    pool_user_parse,
    session_refresh,
    session_start,
    session_start_mfa,
    token_claims_get,
    totp_code_build,
    totp_code_fresh,
    user_rows_delete,
)
