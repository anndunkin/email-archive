"""Build the PST library (libpff, LGPL-3.0-or-later) with three additions to its Python binding:

- attachment.get_item() returns an email attached to another email
- name_to_id_map_entry.get_name() returns (guid, number or text), needed to tell custom contact fields apart
- items of a type libpff does not recognise, and tasks, are readable like any other message

This downloads the unchanged source release (checked by SHA-256), adds the missing parts and builds a wheel.

    python packaging/libpff/build.py <output folder>
    pip install --force-reinstall --no-index --find-links <output folder> libpff-python
"""
import hashlib
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

VERSION = "20261030"
SHA256 = "4c8ac02a2df557feddb367a1e06086ea1e206520a69c95559aeefd6d02a6a059"

FUNCTION = r'''
/* Retrieves the attached item, such as an email attached to another email
 * Returns a Python object if successful, None if there is none or NULL on error
 */
PyObject *pypff_attachment_get_item(
           pypff_item_t *pypff_item,
           PyObject *arguments PYPFF_ATTRIBUTE_UNUSED )
{
	PyObject *item_object        = NULL;
	libcerror_error_t *error     = NULL;
	libpff_item_t *attached_item = NULL;
	static char *function        = "pypff_attachment_get_item";
	int result                   = 0;

	PYPFF_UNREFERENCED_PARAMETER( arguments )

	if( pypff_item == NULL )
	{
		PyErr_Format( PyExc_ValueError, "%s: invalid item.", function );

		return( NULL );
	}
	Py_BEGIN_ALLOW_THREADS

	result = libpff_attachment_get_item( pypff_item->item, &attached_item, &error );

	Py_END_ALLOW_THREADS

	if( result == -1 )
	{
		pypff_error_raise( error, PyExc_IOError, "%s: unable to retrieve attached item.", function );

		libcerror_error_free( &error );

		return( NULL );
	}
	if( ( result == 0 ) || ( attached_item == NULL ) )
	{
		Py_RETURN_NONE;
	}
	item_object = pypff_item_create( attached_item, (PyObject *) pypff_item );

	if( item_object == NULL )
	{
		libpff_item_free( &attached_item, NULL );
	}
	return( item_object );
}
'''
NAME_FUNCTION = r'''
/* Retrieves the name of a named property as a tuple of the GUID and its number or string
 * Returns a Python object if successful or NULL on error
 */
PyObject *pypff_name_to_id_map_entry_get_name(
           pypff_name_to_id_map_entry_t *map_entry,
           PyObject *arguments PYPFF_ATTRIBUTE_UNUSED )
{
	uint8_t guid[ 16 ];

	PyObject *result_object  = NULL;
	libcerror_error_t *error = NULL;
	uint8_t *string          = NULL;
	static char *function    = "pypff_name_to_id_map_entry_get_name";
	size_t string_size       = 0;
	uint32_t number          = 0;
	uint8_t entry_type       = 0;

	PYPFF_UNREFERENCED_PARAMETER( arguments )

	if( ( map_entry == NULL )
	 || ( map_entry->name_to_id_map_entry == NULL ) )
	{
		PyErr_Format( PyExc_ValueError, "%s: invalid name to ID map entry.", function );

		return( NULL );
	}
	if( ( libpff_name_to_id_map_entry_get_type( map_entry->name_to_id_map_entry, &entry_type, &error ) != 1 )
	 || ( libpff_name_to_id_map_entry_get_guid( map_entry->name_to_id_map_entry, guid, 16, &error ) != 1 ) )
	{
		goto on_error;
	}
	if( entry_type == LIBPFF_NAME_TO_ID_MAP_ENTRY_TYPE_NUMERIC )
	{
		if( libpff_name_to_id_map_entry_get_number( map_entry->name_to_id_map_entry, &number, &error ) != 1 )
		{
			goto on_error;
		}
		return( Py_BuildValue( "y#k", (char *) guid, (Py_ssize_t) 16, (unsigned long) number ) );
	}
	if( ( libpff_name_to_id_map_entry_get_utf8_string_size( map_entry->name_to_id_map_entry, &string_size, &error ) != 1 )
	 || ( string_size == 0 ) )
	{
		goto on_error;
	}
	string = (uint8_t *) PyMem_Malloc( string_size );

	if( string == NULL )
	{
		return( PyErr_NoMemory() );
	}
	if( libpff_name_to_id_map_entry_get_utf8_string( map_entry->name_to_id_map_entry, string, string_size, &error ) != 1 )
	{
		PyMem_Free( string );

		goto on_error;
	}
	result_object = Py_BuildValue( "y#s#", (char *) guid, (Py_ssize_t) 16, (char *) string, (Py_ssize_t) ( string_size - 1 ) );

	PyMem_Free( string );

	return( result_object );

on_error:
	if( error != NULL )
	{
		pypff_error_raise( error, PyExc_IOError, "%s: unable to retrieve name.", function );

		libcerror_error_free( &error );
	}
	else
	{
		PyErr_Format( PyExc_IOError, "%s: unable to retrieve name.", function );
	}
	return( NULL );
}
'''
NAME_PROTOTYPE = ("PyObject *pypff_name_to_id_map_entry_get_name(\n           pypff_name_to_id_map_entry_t *map_entry,\n"
                  "           PyObject *arguments );\n\n")
NAME_METHOD = ('PyMethodDef pypff_name_to_id_map_entry_object_methods[] = {\n\n\t{ "get_name",\n'
               '\t  (PyCFunction) pypff_name_to_id_map_entry_get_name,\n\t  METH_NOARGS,\n'
               '\t  "get_name() -> Tuple(bytes, int or str)\\n" },\n')
UNKNOWN_ITEM = ("\tif( ( item_type == LIBPFF_ITEM_TYPE_UNDEFINED )\n\t || ( item_type == LIBPFF_ITEM_TYPE_UNKNOWN )\n"
                "\t || ( item_type == LIBPFF_ITEM_TYPE_TASK ) )\n\t{\n\t\ttype_object = &pypff_message_type_object;\n\t}\n")
PROTOTYPE = "PyObject *pypff_attachment_get_item(\n           pypff_item_t *pypff_item,\n           PyObject *arguments );\n\n"
METHOD = ('\t{ "get_item",\n\t  (PyCFunction) pypff_attachment_get_item,\n\t  METH_NOARGS,\n'
          '\t  "get_item() -> Object or None\\n"\n\t  "\\n"\n\t  "Retrieves the attached item." },\n\n')


def _insert(path: Path, before: str, text: str):
    s = path.read_text(encoding="utf-8")
    if s.count(before) != 1:
        raise SystemExit(f"{path.name}: the source is not as expected")
    path.write_text(s.replace(before, text + before), encoding="utf-8", newline="\n")


def _replace(path: Path, old: str, new: str):
    s = path.read_text(encoding="utf-8")
    if s.count(old) != 1:
        raise SystemExit(f"{path.name}: the source is not as expected")
    path.write_text(s.replace(old, new), encoding="utf-8", newline="\n")


def _append(path: Path, text: str):
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(text)


def main(out: Path):
    out = out.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        subprocess.run([sys.executable, "-m", "pip", "download", "--no-deps", "--no-binary", ":all:", "--dest", str(tmp),
                        f"libpff-python=={VERSION}"], check=True)
        archive = next(tmp.glob("*.tar.gz"))
        if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
            raise SystemExit("The libpff source does not match the expected checksum")
        with tarfile.open(archive) as t:
            t.extractall(tmp / "src", filter="data")
        src = next((tmp / "src").iterdir())
        code = src / "pypff" / "pypff_attachment.c"
        _insert(src / "pypff" / "pypff_attachment.h", "PyObject *pypff_attachment_get_size(", PROTOTYPE)
        _insert(code, '\t{ "get_size",\n', METHOD)
        _append(code, FUNCTION)
        names = src / "pypff" / "pypff_name_to_id_map_entry"
        _insert(names.with_suffix(".h"), "int pypff_name_to_id_map_entry_init(", NAME_PROTOTYPE)
        _replace(names.with_suffix(".c"), "PyMethodDef pypff_name_to_id_map_entry_object_methods[] = {\n", NAME_METHOD)
        _append(names.with_suffix(".c"), NAME_FUNCTION)
        _insert(src / "pypff" / "pypff_item.c", "\titem_object = pypff_item_new(\n\t               type_object,", UNKNOWN_ITEM)
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(out), str(src)], check=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
