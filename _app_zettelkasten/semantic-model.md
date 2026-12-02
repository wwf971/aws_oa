
the hierarchy is workspace --> 

This document proposes a possible solution for accomodating application in a general-purpose framework that does not have built-in/hard coded knowledge of the application semantics.

The basic ideas is to make the backend logic a series of operations on objects, object types.


For type, object, index, view, each can have a standard set of operations, as introduced below:

## Type Operations

1. basic CRUD operations.

## Object Operations

1. basic CRUD operations.
  - create object of given type. including: metadata, and first version.
  - fetch object by id. including: fetch metadata, fetch given version.
  - delete object of given id.
  - 

2. relationship between objects.


----service boundary------


## Object


Each version of object is read-only. This benefits implementation.

object           --> (obj_id, obj_name, obj_metadata, obj_version_list)
obj_version_list --> (version_id, obj_data, parent_version_id_list)*


obj_data:
    # one field that describes is the data a diff, or a full one.

obj_

```
obj1 v1 --> v2
```

Each object at given version has an object id, and an version id.

## Object Hierarchy

Object can include other object as children.



## Types

A type declares the data format of an object. each object has a type.

Typical implementation: json schema.


more complex topoics:

support inheritage of types.

Each type has an id. Type name is can be changed.

## View

object data --> view

Embed view: how an object is displayed when embedded in another object.

Main view: how an object is displayed when focused on.

React component using module federation.

Some views can be considered bound to certain type, but it's possible to have more general purpose views that can display objects of multiple types.

The knowledge of whether an object can be displayed using a view is made clear by whether `obj.type_id` is within `view.type_id_list`

## Index

For each type of object, how to generate an index


## Backend Implementation

Each storage service itself should be self-contained or self-releaving. A metadata table in sql database can be heavily utilized to accelerate locating of resource objects, but should always be considered derived data, not source of truth, and should always be able to be re-constructed from the storage service.

For example, for s3 storage service:


## Two major way pattern fetching object

The two most common pattern of fetching objects are fetched from the service boundary: 1. search, 2. traverse.

Traverse means starting from some given objects(for example objects displayed in main page), and fetching other objects that is related to it.



## Application cases


### browser tab management


## Note taken when reading a book/research article/exercise

Common format of the material that get read: pdf.

