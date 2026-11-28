# api gateway websocket api with a lambda proxy integration: ensure/delete,
# shared by all sub-projects. it is what a notification channel of a service
# is made of (@react-doc/package/aws-utils/doc/notify-contract.md#on-aws);
# the code answering it is aws_utils notify_channel_util.py. wiring order:
#
#   websocket_api_ensure -> websocket_lambda_integration_ensure
#   -> websocket_route_ensure (each route) -> websocket_stage_ensure
#   -> lambda_invoke_permission_ensure (lambda_util, with its own statement id)
#
# a websocket api routes a frame by $request.body.action; $connect,
# $disconnect and $default always exist. a route answering a frame with a
# frame (two-way) has a route response $default. a websocket api has no
# $default stage: its endpoint is wss://{id}.execute-api.{region}.amazonaws.com/{stage},
# and the endpoint a lambda posts to a channel at is the same with https.
# a change of a route reaches the stage only by a deployment, made here when
# something changed.
#
# authorization: none at the api. the channels of this project are opened
# with a ticket a route of the service's http api made (checked there), so
# $connect itself checks the ticket.

from aws_utils.http_api_util import http_api_find

ROUTE_SELECTION_EXPRESSION = "$request.body.action"
ROUTE_RESPONSE_KEY = "$default"


def websocket_api_ensure(apigw, api_name):
    """-> (api id, wss endpoint without the stage)."""
    api = http_api_find(apigw, api_name)
    if api is not None and api.get("ProtocolType") != "WEBSOCKET":
        raise RuntimeError(f"an api named {api_name} exists and is not a websocket api ({api.get('ProtocolType')})")
    if api is None:
        api = apigw.create_api(
            Name=api_name, ProtocolType="WEBSOCKET", RouteSelectionExpression=ROUTE_SELECTION_EXPRESSION
        )
        print(f"websocket api created: {api_name} ({api['ApiId']})")
    else:
        print(f"websocket api already exists: {api_name} ({api['ApiId']})")
        if api.get("RouteSelectionExpression") != ROUTE_SELECTION_EXPRESSION:
            apigw.update_api(ApiId=api["ApiId"], RouteSelectionExpression=ROUTE_SELECTION_EXPRESSION)
            print("  route selection: updated")
    return api["ApiId"], api["ApiEndpoint"]


def websocket_lambda_integration_ensure(apigw, api_id, lambda_arn, region):
    """the lambda proxy integration: a websocket api names the lambda by its
    invocation uri, not by its arn as an http api does. -> (integration id,
    is_changed)."""
    uri = f"arn:aws:apigateway:{region}:lambda:path/2015-03-31/functions/{lambda_arn}/invocations"
    for integration in apigw.get_integrations(ApiId=api_id)["Items"]:
        if integration.get("IntegrationUri") == uri:
            print("  lambda integration: ok")
            return integration["IntegrationId"], False
    integration_id = apigw.create_integration(
        ApiId=api_id, IntegrationType="AWS_PROXY", IntegrationUri=uri, IntegrationMethod="POST"
    )["IntegrationId"]
    print("  lambda integration: created")
    return integration_id, True


def websocket_route_ensure(apigw, api_id, route_key, integration_id, is_answered):
    """a route to the integration; is_answered: what the lambda answers is
    sent back to the page as a frame (two-way). -> is_changed."""
    target = f"integrations/{integration_id}"
    selection = ROUTE_RESPONSE_KEY if is_answered else None
    existing = None
    for route in apigw.get_routes(ApiId=api_id)["Items"]:
        if route["RouteKey"] == route_key:
            existing = route
    is_changed = False
    if existing is None:
        params = {"ApiId": api_id, "RouteKey": route_key, "Target": target, "AuthorizationType": "NONE"}
        if selection:
            params["RouteResponseSelectionExpression"] = selection
        route_id = apigw.create_route(**params)["RouteId"]
        print(f"  route {route_key}: created")
        is_changed = True
    else:
        route_id = existing["RouteId"]
        if existing.get("Target") != target or existing.get("RouteResponseSelectionExpression") != selection:
            params = {"ApiId": api_id, "RouteId": route_id, "Target": target}
            if selection:
                params["RouteResponseSelectionExpression"] = selection
            apigw.update_route(**params)
            print(f"  route {route_key}: updated")
            is_changed = True
    if is_answered:
        response_list = apigw.get_route_responses(ApiId=api_id, RouteId=route_id)["Items"]
        if not any(one.get("RouteResponseKey") == ROUTE_RESPONSE_KEY for one in response_list):
            apigw.create_route_response(ApiId=api_id, RouteId=route_id, RouteResponseKey=ROUTE_RESPONSE_KEY)
            print(f"  route {route_key}: its answer goes back to the page")
            is_changed = True
    if not is_changed:
        print(f"  route {route_key}: ok")
    return is_changed


def websocket_stage_ensure(apigw, api_id, stage_name, throttle, is_deploy_needed=False):
    """the stage with its request rate limit ({rate_limit, burst_limit}), and
    a deployment of the routes when something changed or it has none."""
    setting = {
        "ThrottlingRateLimit": float(throttle["rate_limit"]),
        "ThrottlingBurstLimit": int(throttle["burst_limit"]),
    }
    stage = None
    for one in apigw.get_stages(ApiId=api_id)["Items"]:
        if one["StageName"] == stage_name:
            stage = one
    if stage is None:
        apigw.create_stage(ApiId=api_id, StageName=stage_name, DefaultRouteSettings=setting)
        print(f"  stage {stage_name}: created")
        is_deploy_needed = True
    else:
        setting_current = stage.get("DefaultRouteSettings", {})
        if any(setting_current.get(key) != value for key, value in setting.items()):
            apigw.update_stage(ApiId=api_id, StageName=stage_name, DefaultRouteSettings=dict(setting_current, **setting))
            print(f"  stage {stage_name}: throttle updated")
        else:
            print(f"  stage {stage_name}: ok")
        if not stage.get("DeploymentId"):
            is_deploy_needed = True
    if is_deploy_needed:
        apigw.create_deployment(ApiId=api_id, StageName=stage_name, Description="routes of ensure")
        print(f"  stage {stage_name}: deployed")


def websocket_endpoint_build(api_endpoint, stage_name):
    """(wss url a page opens a channel at, https endpoint a lambda posts to
    a channel at) of a stage."""
    url = f"{api_endpoint.rstrip('/')}/{stage_name}"
    endpoint = ("https://" + url[len("wss://"):]) if url.startswith("wss://") else url
    return url, endpoint
