# the throwaway provider check_deploy.py deploys to walk the DEPLOYED subsystem
# with: the sample service Probe (../service_sample.py) behind the frame of a
# provider (/aws_utils/service_provider_util.py), as the lambda_function.py of
# any provider sub-project is written. zipped with service_sample.py,
# service_provider_util.py, service_define.py of react-doc, id_util.py,
# time_text_util.py and lambda_door_util.py at the top level.
#
# environment:
#   FUNCTION_SUBSYSTEM   the api function of the subsystem: how the script asks another
#                     instance (the door between subsystems)

from service_provider_util import provider_build
from service_sample import Probe, sample_resource_make

lambda_handler = provider_build(Probe, sample_resource_make)
