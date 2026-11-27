# exp2json: language-neutral schema descriptions for the Python and Tcl
# runtimes (doc/binding/SPEC.md).
if(SC_PYTHON_GENERATOR)
  include_directories(${SC_SOURCE_DIR}/include ${SC_SOURCE_DIR}/include/express)
  set(exp2json_SOURCES exp2json.c ../express/fedex.c)
  if(BUILD_SHARED_LIBS)
    SC_ADDEXEC(exp2json SOURCES ${exp2json_SOURCES} LINK_LIBRARIES express)
  else()
    SC_ADDEXEC(exp2json SOURCES ${exp2json_SOURCES} LINK_LIBRARIES express-static)
  endif()
endif(SC_PYTHON_GENERATOR)
