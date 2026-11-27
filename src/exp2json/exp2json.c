/*
 * exp2json: write a language-neutral description of each EXPRESS schema.
 *
 * The description is data, not code: the Python and Tcl runtimes build
 * their classes from it.  Format "stepcode-schema/1", documented in
 * doc/binding/SPEC.md.  Output is deterministic: names are lower case
 * and declarations are sorted, so the file diffs cleanly.
 *
 * Usage: exp2json [-o DIR] schema.exp     (writes DIR/<schema>.json)
 */

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "express/express.h"
#include "express/resolve.h"

static const char * out_dir = ".";
static Schema current;      /* the schema being written */

/* --- small helpers ------------------------------------------------- */

static char * lower( const char * s ) {
    static char buf[4][512];
    static int slot = 0;
    char * out = buf[slot = ( slot + 1 ) % 4];
    size_t i = 0;
    for( ; s && s[i] && i < sizeof buf[0] - 1; i++ ) {
        out[i] = ( char ) tolower( ( unsigned char ) s[i] );
    }
    out[i] = '\0';
    return out;
}

static void name( FILE * f, const char * s ) {
    fprintf( f, "\"%s\"", lower( s ) );
}

/* A declaration's name; qualified as "schema.name" when it was
 * interfaced from another schema. */
static void qualified( FILE * f, Scope decl ) {
    if( decl->superscope && decl->superscope != current ) {
        fprintf( f, "\"%s.", lower( decl->superscope->symbol.name ) );
        fprintf( f, "%s\"", lower( decl->symbol.name ) );
    } else {
        name( f, decl->symbol.name );
    }
}

static int by_name( const void * a, const void * b ) {
    return strcmp( *( char * const * ) a, *( char * const * ) b );
}

/* Collect the names of all objects of one kind in a dictionary, sorted. */
static char ** sorted_names( Dictionary d, char kind, int * n ) {
    DictionaryEntry de;
    void * x;
    int cap = 64, count = 0;
    char ** names = malloc( cap * sizeof * names );
    DICTdo_type_init( d, &de, kind );
    while( ( x = DICTdo( &de ) ) != 0 ) {
        if( count == cap ) {
            names = realloc( names, ( cap *= 2 ) * sizeof * names );
        }
        names[count++] = ( ( Scope ) x )->symbol.name;
    }
    qsort( names, count, sizeof * names, by_name );
    *n = count;
    return names;
}

/* An integer bound, or null for '?' and for bounds given by expression. */
static void bound( FILE * f, Expression e ) {
    if( e && e != LITERAL_INFINITY && EXPget_type( e ) == Type_Integer ) {
        fprintf( f, "%d", e->u.integer );
    } else {
        fputs( "null", f );
    }
}

static void where_labels( FILE * f, Linked_List where ) {
    int first = 1, unnamed = 0;
    fputs( "[", f );
    LISTdo( where, w, Where ) {
        fputs( first ? "" : ", ", f );
        first = 0;
        if( w->label && strcmp( w->label->name, "<unnamed>" ) ) {
            name( f, w->label->name );
        } else {
            fprintf( f, "\"wr%d\"", ++unnamed );
        }
    } LISTod
    fputs( "]", f );
}

/* --- type specifications -------------------------------------------- */

static void spec( FILE * f, Type t );

/* The structure of a type, ignoring its own name. */
static void body( FILE * f, Type t ) {
    TypeBody b = TYPEget_body( t );
    const char * kind = 0;
    if( TYPEget_head( t ) ) {
        spec( f, TYPEget_head( t ) );
        return;
    }
    switch( b->type ) {
        case integer_: fputs( "\"integer\"", f ); return;
        case number_:  fputs( "\"number\"", f ); return;
        case boolean_: fputs( "\"boolean\"", f ); return;
        case logical_: fputs( "\"logical\"", f ); return;
        case generic_: fputs( "\"generic\"", f ); return;
        case real_:
            if( b->precision ) {
                fputs( "{\"base\": \"real\", \"precision\": ", f );
                bound( f, b->precision );
                fputs( "}", f );
            } else {
                fputs( "\"real\"", f );
            }
            return;
        case string_:
        case binary_:
            if( b->precision ) {
                fprintf( f, "{\"base\": \"%s\", \"width\": ",
                         b->type == string_ ? "string" : "binary" );
                bound( f, b->precision );
                fprintf( f, ", \"fixed\": %s}", b->flags.fixed ? "true" : "false" );
            } else {
                fputs( b->type == string_ ? "\"string\"" : "\"binary\"", f );
            }
            return;
        case entity_:
            qualified( f, b->entity );
            return;
        case array_: kind = "array"; break;
        case bag_:   kind = "bag"; break;
        case set_:   kind = "set"; break;
        case list_:  kind = "list"; break;
        case aggregate_: kind = "aggregate"; break;
        default:
            fprintf( f, "{\"unsupported\": %d}", ( int ) b->type );
            return;
    }
    fprintf( f, "{\"aggregate\": \"%s\", \"lo\": ", kind );
    bound( f, b->lower );
    fputs( ", \"hi\": ", f );
    bound( f, b->upper );
    if( b->flags.unique ) {
        fputs( ", \"unique\": true", f );
    }
    if( b->flags.optional ) {
        fputs( ", \"optional\": true", f );
    }
    fputs( ", \"of\": ", f );
    spec( f, TYPEget_base_type( t ) );
    fputs( "}", f );
}

/* A reference by name to a declared type or entity, else the structure. */
static void spec( FILE * f, Type t ) {
    if( TYPEis_entity( t ) ) {
        qualified( f, TYPEget_body( t )->entity );
    } else if( t->symbol.name && t->superscope && SCOPEis_schema( t->superscope ) ) {
        qualified( f, t );
    } else {
        body( f, t );
    }
}

/* --- declarations --------------------------------------------------- */

static int by_ordinal( const void * a, const void * b ) {
    return ( *( Expression const * ) a )->u.integer - ( *( Expression const * ) b )->u.integer;
}

static void enumeration( FILE * f, Type t ) {
    DictionaryEntry de;
    Expression x, items[4096];
    int n = 0, i;
    DICTdo_type_init( TYPEget_enum_tags( t ), &de, OBJ_ENUM );
    while( ( x = ( Expression ) DICTdo( &de ) ) != 0 && n < 4096 ) {
        items[n++] = x;
    }
    qsort( items, n, sizeof items[0], by_ordinal );
    fputs( "\"kind\": \"enumeration\", \"items\": [", f );
    for( i = 0; i < n; i++ ) {
        fputs( i ? ", " : "", f );
        name( f, EXPget_name( items[i] ) );
    }
    fputs( "]", f );
}

static void select_type( FILE * f, Type t ) {
    int first = 1;
    fputs( "\"kind\": \"select\", \"items\": [", f );
    LISTdo( TYPEget_body( t )->list, member, Type ) {
        fputs( first ? "" : ", ", f );
        first = 0;
        spec( f, member );
    } LISTod
    fputs( "]", f );
}

static void type_decl( FILE * f, Type t ) {
    if( TYPEis_enumeration( t ) && !TYPEget_head( t ) ) {
        enumeration( f, t );
    } else if( TYPEis_select( t ) && !TYPEget_head( t ) ) {
        select_type( f, t );
    } else {
        fputs( "\"kind\": \"defined\", \"of\": ", f );
        body( f, t );
    }
    fputs( ", \"where\": ", f );
    where_labels( f, TYPEget_where( t ) );
}

/* For SELF\parent.attr, the entity whose attribute is redeclared. */
static const char * redeclares( Variable v ) {
    Expression e = VARget_name( v );
    if( TYPEis_expression( EXPget_type( e ) ) && e->e.op_code == OP_DOT ) {
        Expression g = e->e.op1;
        if( g && TYPEis_expression( EXPget_type( g ) ) && g->e.op_code == OP_GROUP ) {
            return EXPget_name( g->e.op2 );
        }
    }
    return 0;
}

static void attribute( FILE * f, Variable v ) {
    const char * from = redeclares( v );
    fputs( "{\"name\": ", f );
    name( f, VARget_simple_name( v ) );
    fputs( ", \"type\": ", f );
    spec( f, VARget_type( v ) );
    if( VARget_optional( v ) ) {
        fputs( ", \"optional\": true", f );
    }
    if( from ) {
        fputs( ", \"redeclares\": ", f );
        name( f, from );
    }
    if( VARget_inverse( v ) ) {
        fputs( ", \"for\": ", f );
        name( f, VARget_simple_name( VARget_inverse( v ) ) );
    }
    fputs( "}", f );
}

/* attributes of one kind: 'e'xplicit, 'd'erived or 'i'nverse */
static void attributes( FILE * f, Entity e, char kind ) {
    int first = 1;
    fputs( "[", f );
    LISTdo( ENTITYget_attributes( e ), v, Variable ) {
        char k = VARget_inverse( v ) ? 'i' : VARis_derived( v ) ? 'd' : 'e';
        if( k == kind ) {
            fputs( first ? "\n        " : ",\n        ", f );
            first = 0;
            attribute( f, v );
        }
    } LISTod
    fputs( first ? "]" : "\n      ]", f );
}

static void entity_decl( FILE * f, Entity e ) {
    int first = 1;
    fprintf( f, "\"abstract\": %s,\n      \"supertypes\": [",
             ENTITYget_abstract( e ) ? "true" : "false" );
    LISTdo( ENTITYget_supertypes( e ), s, Entity ) {
        fputs( first ? "" : ", ", f );
        first = 0;
        qualified( f, s );
    } LISTod
    fputs( "],\n      \"attributes\": ", f );
    attributes( f, e, 'e' );
    fputs( ",\n      \"derived\": ", f );
    attributes( f, e, 'd' );
    fputs( ",\n      \"inverse\": ", f );
    attributes( f, e, 'i' );
    fputs( ",\n      \"where\": ", f );
    where_labels( f, ENTITYget_where( e ) );
}

/* USE FROM / REFERENCE FROM: whole schemas, then single (renamed) items,
 * sorted by local name.  The runtime loads the named schemas' own
 * descriptions, as an import. */
static int by_local_name( const void * a, const void * b ) {
    return strcmp( ( *( Rename * const * ) a )->nnew->name,
                   ( *( Rename * const * ) b )->nnew->name );
}

static int interface_kind( FILE * f, const char * kind, Linked_List whole,
                           Dictionary items, int first ) {
    DictionaryEntry de;
    Rename * r, * list[4096];
    int n = 0, i;
    LISTdo( whole, ws, Schema ) {
        if( !ws ) {
            continue;
        }
        fprintf( f, "%s\n    {\"%s\": ", first ? "" : ",", kind );
        name( f, ws->symbol.name );
        fputs( ", \"items\": null}", f );
        first = 0;
    } LISTod
    if( items ) {
        DICTdo_init( items, &de );
        while( ( r = ( Rename * ) DICTdo( &de ) ) != 0 && n < 4096 ) {
            list[n++] = r;
        }
    }
    qsort( list, n, sizeof list[0], by_local_name );
    for( i = 0; i < n; i++ ) {
        r = list[i];
        fprintf( f, "%s\n    {\"%s\": ", first ? "" : ",", kind );
        name( f, r->schema_sym->name );
        fputs( ", \"items\": [{\"name\": ", f );
        name( f, r->old->name );
        if( strcmp( r->nnew->name, r->old->name ) ) {
            fputs( ", \"as\": ", f );
            name( f, r->nnew->name );
        }
        fputs( "}]}", f );
        first = 0;
    }
    return first;
}

static void interface( FILE * f, Schema s ) {
    int first = 1;
    fputs( ",\n  \"interface\": [", f );
    first = interface_kind( f, "use", s->u.schema->use_schemas, s->u.schema->usedict, first );
    first = interface_kind( f, "reference", s->u.schema->ref_schemas, s->u.schema->refdict, first );
    fputs( first ? "]" : "\n  ]", f );
}

static void schema( Schema s ) {
    char path[1024];
    char ** names;
    int n, i;
    FILE * f;

    current = s;
    snprintf( path, sizeof path, "%s/%s.json", out_dir, lower( s->symbol.name ) );
    if( !( f = fopen( path, "w" ) ) ) {
        perror( path );
        exit( 1 );
    }
    fputs( "{\n  \"format\": \"stepcode-schema/1\",\n  \"schema\": ", f );
    name( f, s->symbol.name );
    interface( f, s );

    fputs( ",\n  \"types\": {", f );
    names = sorted_names( s->symbol_table, OBJ_TYPE, &n );
    for( i = 0; i < n; i++ ) {
        Type t = ( Type ) DICTlookup( s->symbol_table, names[i] );
        fprintf( f, "%s\n    ", i ? "," : "" );
        name( f, names[i] );
        fputs( ": {", f );
        type_decl( f, t );
        fputs( "}", f );
    }
    free( names );

    fputs( "\n  },\n  \"entities\": {", f );
    names = sorted_names( s->symbol_table, OBJ_ENTITY, &n );
    for( i = 0; i < n; i++ ) {
        Entity e = ( Entity ) DICTlookup( s->symbol_table, names[i] );
        fprintf( f, "%s\n    ", i ? "," : "" );
        name( f, names[i] );
        fputs( ": {\n      ", f );
        entity_decl( f, e );
        fputs( "\n    }", f );
    }
    free( names );
    fputs( "\n  }\n}\n", f );
    fclose( f );
    printf( "%s\n", path );
}

/* --- fedex hooks ---------------------------------------------------- */

static void backend( Express model ) {
    DictionaryEntry de;
    Schema s;
    DICTdo_type_init( model->symbol_table, &de, OBJ_SCHEMA );
    while( ( s = ( Schema ) DICTdo( &de ) ) != 0 ) {
        schema( s );
    }
}

static int options( int c, char * arg ) {
    if( c == 'o' ) {
        out_dir = arg;
        return 0;
    }
    return 1;
}

static void usage( void ) {
    fprintf( stderr, "usage: %s [-o DIR] schema.exp\n", EXPRESSprogram_name );
    exit( 2 );
}

void EXPRESSinit_init( void ) {
    EXPRESSbackend = backend;
    EXPRESSgetopt = options;
    strcat( EXPRESSgetopt_options, "o:" );
    ERRORusage_function = usage;
}
