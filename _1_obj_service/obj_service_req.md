<!-- This is a minimalist requirement document, aiming at letting reader get a overall grasp of core concepts/workflows, and design and implementation requirement, at a few glances-->

Object should be considered a general purpose wrapper of instance of various concepts in various application layers. Each object should have a type provided by _3_tag_and_type service. For the time being, we assum the object's type should be given upon its creation, and could not be changed

Each object's data is stored in version items as an Object(or dict in pythonic language). What the item shape(especially the shape of data entry) should be like, and how to interpret the semantic of the data, is the job of services at application layer utilizing this object service.

Each object should be able to be optionally assigned an easy-to-understand name(alias), either generated/assigned programatically or manually by application layer.

## Relationship Between Objects

The service should support logging relationship between objects. Conceptually a relationship can be written as `(objA_verX, typeId, objB_verX, params)`. The type is also provided by _3_tag_and_type_service. objA is considered the host of the reltionship, and objB is considered guest. Both host and guest object should log this relationship in its version item. In other words, an object needs to main a list of relationship where it serves as host, and one where it serves as guest, separately. `params` is an Object, whose data format and semantics are stipulated by application layer.

Create/Update/Delete any one of the relationship will trigger automatic version update of both guest and host object, in a transactional manner.

A special way of specifying guest object version that always specifies HEAD of guest object version(objB_HEAD) should be supported.

The relationship can go across objects of different history models.

A special DynamoDB table explicitly records relationship whose host or guest is HEAD object.

Retrival of all host objects pointing of a given guest HEAD object via some relationship, or query in reverse direction, should be able to be executed efficiently. For all kinds of operation that involves updating this table, the update should be included in the transaction.

## History Models

Each version of a project should support optionally get assigned a easy-to-understand name(alias). At application layer, the name might be generated automatically and assigned programatically for a batch of versions, or crafted by human/ai agent for the specific version.



### Versions Of Objects: DAG History

If using DAG history model, one object can have multiple versions, relationship between versions in its most complete form is an DAG graph. For one version, it's parent versions should be described using a dict, with value string being version id, and key string being the relationship to this parent version. There should be a standard list of key string values. Current version(HEAD) should be stored in object metadata.

Removing a parent version should also update child verion's parent versions dict. This should be done in a transaction.

### Versions Of Objects: Timeline History

If using timeline history model, one object can have multiple versions, each identified by an unix timestamp. This design naturally provides a linear version history along timeline. For the time being, let us assume current version(HEAD) to be the version that is latest.

Under timeline history model, a verion's parent version, if existing, should be an earlier version, but no necessarily the previous version(the one directly before it in timeline). This is totally dependent on the semantic model at application layer. For example, automatic and manual backups could be considered different series of backups, and backups only have version of same backup type as parent version. A version's parent version can be null.


For all kinds history models, deleted status should be recorded in metatadata, not by adding a special version indicating deleted status(s3-style). Permanent removal should be executed in an atomic transactional procedure.

Enough freedom should be provided to allow arbitrarily manipulation/edition of history of an object, with only necessary limitations(for example, deleting the only remaining version should not be allowed). And a version is always allowed to have or set to have no parent version(s).

This service does not impose immutability limit on objects. In-place update of objects and objects relationships(including create/delete/update of parameters etc) should be allowed. In case the update is on the relationship, the principal should be able to choose whether or not to update version of host/guest object, respectively.

The application layer may impose strict immutability, or may allow in-place update without appending a new version for minor changes, based on their need

## Implementaiton Preference

Each object typically has one metadata item in an object DynamoDB table, and multiple items each corresponding to one version in another DynamoDB table. Objects using different history models should be stored in different tables.


Each user's objects should be completely separated from other users' objects.