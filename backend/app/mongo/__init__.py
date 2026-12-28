"""MongoDB: a complete, current copy of the app's data, and job search by meaning.

The app works from its local database, so it stays fast and keeps working offline. When MONGODB_URI is set, every
committed change is copied to MongoDB within seconds, and the copy can be restored on another computer.

  connection.py  opens and checks the connection
  schema.py      the collections: one per table, with validation rules and indexes
  mirror.py      records local changes and sends them
  restore.py     fills an empty app from MongoDB
  meaning.py     embeddings (MongoDB's Voyage AI models) and the search that uses them
  __main__.py    the commands behind mongodb.cmd
"""
