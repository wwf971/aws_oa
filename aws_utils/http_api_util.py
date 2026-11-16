# api gateway http api with cognito jwt authorizer + lambda proxy integration:
# ensure/delete, shared by all sub-projects. the typical wiring order is:
#
#   http_api_ensure -> jwt_authorizer_ensure -> lambda_integration_ensure
#   -> api_route_ensure -> api_stage_ensure -> lambda_invoke_permission_ensure
#     (last one in lambda_util)
#
# optional on top: a route without an authorizer (api_route_ensure with
# authorizer_id None), several accepted app clients (jwt_authorizer_ensure
# with a list), an own cors configuration (http_api_ensure cors_config), and
# request rate limits (api_stage_throttle_ensure, after the stage exists).

AUTHORIZER_NAME = "cognito-jwt"

# cors allows any origin, so during development a local dev server can call
# the deployed api directly
CORS_CONFIG = {
    "AllowOrigins": ["*"],
    "AllowMethods": ["*"],
    "AllowHeaders": ["authorization", "content-type"],
    "MaxAge": 3600,
}


def http_api_find(apigw, api_name):
    params = {}
    while True:
        page = apigw.get_apis(**params)
        for api in page["Items"]:
            if api["Name"] == api_name:
                return api
        if "NextToken" not in page:
            return None
        params["NextToken"] = page["NextToken"]


def http_api_ensure(apigw, api_name, cors_config=None):
    """cors_config: the cors configuration of the api when it is not the
    default CORS_CONFIG; given, it is also kept up to date on an existing api
    (without it an existing api keeps the cors configuration it has)."""
    api = http_api_find(apigw, api_name)
    if api is None:
        api = apigw.create_api(
            Name=api_name,
            ProtocolType="HTTP",
            CorsConfiguration=cors_config or CORS_CONFIG,
        )
        print(f"http api created: {api_name} ({api['ApiId']})")
        return api["ApiId"], api["ApiEndpoint"]

    print(f"http api already exists: {api_name} ({api['ApiId']})")
    if cors_config is not None:
        cors_current = api.get("CorsConfiguration", {})
        if all(cors_current.get(key) == value for key, value in cors_config.items()):
            print("  cors: ok")
        else:
            apigw.update_api(ApiId=api["ApiId"], CorsConfiguration=cors_config)
            print("  cors: updated")
    return api["ApiId"], api["ApiEndpoint"]


def jwt_authorizer_ensure(apigw, api_id, issuer, audience):
    """audience: the id of the app client whose tokens are accepted, or a
    list of ids when several app clients are."""
    audience_list = list(audience) if isinstance(audience, (list, tuple)) else [audience]
    jwt_config = {"Audience": audience_list, "Issuer": issuer}
    existing = None
    for authorizer in apigw.get_authorizers(ApiId=api_id)["Items"]:
        if authorizer["Name"] == AUTHORIZER_NAME:
            existing = authorizer
    if existing is None:
        authorizer_id = apigw.create_authorizer(
            ApiId=api_id,
            Name=AUTHORIZER_NAME,
            AuthorizerType="JWT",
            IdentitySource=["$request.header.Authorization"],
            JwtConfiguration=jwt_config,
        )["AuthorizerId"]
        print(f"jwt authorizer created: {AUTHORIZER_NAME}")
        return authorizer_id

    authorizer_id = existing["AuthorizerId"]
    if existing.get("JwtConfiguration") == jwt_config:
        print(f"jwt authorizer already exists: {AUTHORIZER_NAME}, ok")
    else:
        apigw.update_authorizer(
            ApiId=api_id, AuthorizerId=authorizer_id, JwtConfiguration=jwt_config
        )
        print(f"jwt authorizer updated: {AUTHORIZER_NAME}")
    return authorizer_id


def lambda_integration_ensure(apigw, api_id, lambda_arn):
    for integration in apigw.get_integrations(ApiId=api_id)["Items"]:
        if integration.get("IntegrationUri") == lambda_arn:
            print("lambda integration already exists, ok")
            return integration["IntegrationId"]
    integration_id = apigw.create_integration(
        ApiId=api_id,
        IntegrationType="AWS_PROXY",
        IntegrationUri=lambda_arn,
        PayloadFormatVersion="2.0",
    )["IntegrationId"]
    print("lambda integration created")
    return integration_id


def api_route_ensure(apigw, api_id, route_key, integration_id, authorizer_id=None):
    """authorizer_id None: a public route, answered without a token."""
    target = f"integrations/{integration_id}"
    if authorizer_id is None:
        params_auth = {"AuthorizationType": "NONE"}
    else:
        params_auth = {"AuthorizationType": "JWT", "AuthorizerId": authorizer_id}
    existing = None
    for route in apigw.get_routes(ApiId=api_id)["Items"]:
        if route["RouteKey"] == route_key:
            existing = route
    if existing is None:
        apigw.create_route(ApiId=api_id, RouteKey=route_key, Target=target, **params_auth)
        print(f"route created: {route_key}")
        return
    is_auth_same = (
        existing.get("AuthorizationType") == params_auth["AuthorizationType"]
        and existing.get("AuthorizerId") == authorizer_id
    )
    if existing.get("Target") == target and is_auth_same:
        print(f"route already exists: {route_key}, ok")
    else:
        apigw.update_route(
            ApiId=api_id, RouteId=existing["RouteId"], Target=target, **params_auth
        )
        print(f"route updated: {route_key}")


def api_stage_ensure(apigw, api_id):
    for stage in apigw.get_stages(ApiId=api_id)["Items"]:
        if stage["StageName"] == "$default":
            print("stage $default already exists, ok")
            return
    apigw.create_stage(ApiId=api_id, StageName="$default", AutoDeploy=True)
    print("stage $default created")


def api_stage_throttle_ensure(apigw, api_id, throttle_default=None, throttle_by_route=None):
    """request rate limits of the $default stage, enforced by api gateway
    before the lambda runs. a throttle is {rate_limit, burst_limit}: requests
    per second on average, and how many may arrive at once. throttle_default
    is for every route, throttle_by_route ({route key: throttle}) for single
    routes, which must exist already. a request over the limit gets http 429."""
    stage = apigw.get_stage(ApiId=api_id, StageName="$default")

    def setting_build(throttle):
        return {
            "ThrottlingRateLimit": float(throttle["rate_limit"]),
            "ThrottlingBurstLimit": int(throttle["burst_limit"]),
        }

    def setting_is_same(setting_current, setting):
        return all(setting_current.get(key) == value for key, value in setting.items())

    params = {}
    name_changed_list = []
    if throttle_default is not None:
        setting = setting_build(throttle_default)
        setting_current = stage.get("DefaultRouteSettings", {})
        if not setting_is_same(setting_current, setting):
            params["DefaultRouteSettings"] = dict(setting_current, **setting)
            name_changed_list.append("default")
    # the settings of all routes are sent together: the ones the stage has
    # for other routes are kept as they are
    route_setting_dict = dict(stage.get("RouteSettings", {}))
    for route_key, throttle in (throttle_by_route or {}).items():
        setting = setting_build(throttle)
        setting_current = route_setting_dict.get(route_key, {})
        if not setting_is_same(setting_current, setting):
            route_setting_dict[route_key] = dict(setting_current, **setting)
            params["RouteSettings"] = route_setting_dict
            name_changed_list.append(route_key)
    if not params:
        print("stage throttle: ok")
        return
    apigw.update_stage(ApiId=api_id, StageName="$default", **params)
    print(f"stage throttle updated: {', '.join(name_changed_list)}")


def http_api_delete(apigw, api_name):
    api = http_api_find(apigw, api_name)
    if api is None:
        print(f"http api does not exist: {api_name}")
        return
    apigw.delete_api(ApiId=api["ApiId"])
    print(f"http api deleted: {api_name}")
