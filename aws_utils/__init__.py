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
    lambda_log_group_delete,
    lambda_role_delete,
    lambda_role_ensure,
    lambda_zip_build,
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
    invalidation_create,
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
from aws_utils.time_text_util import (
    PATH_TIME_TEXT_UTIL,
    time_text_get,
    time_zone_parse,
)
from aws_utils.user_identity_util import (
    AUTH_SYSTEM_COGNITO,
    MFA_ACCESS_OK,
    MFA_ACCESS_SETUP_REQUIRED,
    MFA_ACCESS_SIGN_IN_REQUIRED,
    PATH_USER_IDENTITY_UTIL,
    STATUS_ACTIVE,
    STATUS_DISABLED,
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
